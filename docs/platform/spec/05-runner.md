# 05 Runner: host daemon, VMs, sandbox, harness, hooks, sessions, model access, operations

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#05-runner) (DOC-01).

Status: binding.
Components RUN (`agent`: `src/agent_runner/`), GST (`src/agent_guest/`) and SBX (`images/`,
`src/agent_guest/sandbox/`).
Contracts referenced: `03-api.md` §6–§9, data `02-data-model.md` §4–§5, crypto
`04-crypto.md`.
Decisions: ADR-008, -009, -010, -011, -012, -013, -015, -016, -017, -020, -021, -022, -024, -025, -068.
Measured basis: Spike A (VM start), Spike B (sandbox), Spike C (model access).
Where a spike prototype and this
document differ, this document wins; §4.6 lists the spike defects that MUST NOT be carried over.

Rule [E-105](../KONZEPT.md#e-105): where this document describes an interval or a poll that carries an event the user sees, it describes the built state; that place is a defect against the rule, not the intended design.

## 1. Host daemon `agent-runner`

**Today's state that [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) removes** ([KONZEPT E-96](../KONZEPT.md#e-96), 2026-12-22): this section describes the runner as it runs on the macOS of a runner device today.
The target is the launcher of ADR-2020 section 3 as the only program of the platform on macOS; every other function of this host daemon moves to the hub or into a Lima VM by the work packages of [runner-host-inventory.md](../runner-host-inventory.md).
Nothing of this section is extended on macOS; fixes until its package are allowed.

### 1.1 Process and platform

- Python 3.12, one asyncio process, dependencies: `httpx`, `websockets`, `psycopg[binary]` 3, `cryptography` ≥ 50;
  optional extra `agent-runner[login]` adds Playwright for Python (§11.3). macOS arm64 only (KONZEPT §3).
  The one exception: the central executor's own Linux aarch64 host, admitted only with `LOGIN_SANDBOX=container`, where the runner runs no VM (ADR-538 §2, central-executor.md §2).
- Runs as an unprivileged dedicated OS user that owns the Lima instances (`$LIMA_HOME` default of that user).
- Service: system LaunchDaemon `/Library/LaunchDaemons/swiss.dfx.agent-runner.plist` with `UserName=<runner
  user>`, `RunAtLoad`, `KeepAlive`, `ProcessType=Interactive`, `EnvironmentVariables {AGENT_RUNNER_HOME, PATH, HOME}`
  (`HOME`: the runner account's home, so a command run with exactly this environment, `env -i`, finds `~/.lima`),
  logs to `$AGENT_RUNNER_HOME/log/runner.{out,err}.log`.
  Chosen over a LaunchAgent because execution devices are
  headless servers without a GUI login.
  `agent-runner service install|uninstall` writes/removes the plist and
  runs `launchctl bootout`/`bootstrap system` (requires `sudo`); under pytest the plist is written into the test
  home and launchctl is skipped (pattern of `agent_cli.daemon`).
  Both writers of the plist
  (`service.plist_data`, `install.daemons.runner_plist`) set the same keys.
  On a platform device the release's
  `adopt` (`scripts/release/runner_update.py`, ADR-618) rewrites only its `ProgramArguments[0]` once, to
  `<base>/current/.venv/bin/python` of the release layout; every other key stays as the installation wrote it.
- No launchd throttling (HOT-61): without `ProcessType` launchd "will apply light resource limits to the job,
  throttling its CPU usage and I/O bandwidth" (launchd.plist(5)); the runner, its PostgreSQL and the Lima host agents
  then ran clamped to `THREAD_QOS_UTILITY` (`taskinfo`: `qos clamp`), measured against an unclamped process: about
  half the compute under load, a 3 ms sleep took about 15 ms, writes 2.4 times slower.
  `Interactive` runs "with the
  same resource limitations as apps, that is to say, none".
  The maintenance daemon
  (`swiss.dfx.agent-runner.maintenance`) keeps the default limits.
  Children inherit the clamp of the process that
  started them and PostgreSQL detaches (it survives a restart of the runner), so the daemon restarts its own cluster
  when it finds it running at its start, before `start_store` starts it as its child (`store.cluster.
  restart_inherited`, log `runner.store restarted reason=inherited`): after an update, `agent-runner service install`
  (also `--profile platform`), a start by hand and a launchd restart after a crash alike.
  A stop that fails ends the
  start with `store_unavailable` (launchd's `KeepAlive` starts the daemon again).
  The Lima host agents of running VMs keep the clamp until
  their VM starts again (a VM start by the new daemon).
  `agent-runner doctor` warns `service_throttle throttled`
  while the installed plist lacks the key (§1.2).
- Open files (HOT-61, `agent_runner.files`): launchd starts a daemon with 256 (soft; hard unlimited).
  The runner
  reached that with 212-244 descriptors (118 store connections, 19 HTTPS, 33 Unix sockets, 16 pipes for 38 VMs) and
  every task that started a subprocess failed with `EMFILE`.
  Need = 256 + the daemon's store connections
  (`store_size`) + 16 per VM the host's memory could ever carry (`MEMORY_OVERCOMMIT` × memory in VMs of 2 GiB with
  their host share); limit = 4 × need, at least 10 240, in steps of 1 024.
  Neither plist writer sets a resource limit key: launchd.plist(5) documents that `NumberOfFiles` and
  `NumberOfProcesses` of a system-wide daemon also set the machine's `kern.max*` (until ADR-2020 ML-02 both wrote
  `SoftResourceLimits.NumberOfFiles`).
  The daemon raises its soft limit itself at start, before PostgreSQL starts
  (`files.start`; a refused value falls back to `OPEN_MAX` 10 240).
  Right after that it makes the reached soft limit its hard limit as well and bounds its account's processes and its
  core files (`rlimits.bound_runner`, ADR-2020 L2 and L3).
  The cluster inherits that limit; its
  `max_files_per_process` is set to 256 (`store.cluster.ensure_files`, one restart), so 500+ backends cannot fill the
  system's file table (PostgreSQL's default is 1000 per backend).
  Start line `runner.files limit= need= wanted=`,
  stored as `open_files` in `runner.sync_state` for `doctor` (check `open_files`); below the need also `runner.alert
  open_files_limit_low`.
  Task `files-watch`: every 30 s the count of `/dev/fd`, `runner.alert open_files_high open=
  limit= percent=` once above 70 % (again after falling below 60 %).
  A task that fails with `EMFILE`/`ENFILE` (also as
  a cause) logs `task_failed … errno=EMFILE` and `runner.alert open_files_exhausted task= errno= reason=
  too_many_open_files open= limit=`.
  No code of the daemon waits with `select()` (kqueue, `poll`, asyncio).
- Threads of the daemon (`agent_runner.threads`; on 2026-12-02 a pool that kept every thread reached macOS's 16 384
  threads per process and no subprocess, so no work VM, could start any more): the thread pool for file work
  (`bulkio.GrowingPool`) starts a thread only when none waits and ends a thread after 30 s without a step.
  Task
  `threads-watch`: every 30 s the count of the process's threads (`/proc/self/task`, `proc_pidinfo` on macOS),
  `runner.alert threads_high threads= threshold=2048` once above 2048 (again after falling below 1536); the metrics
  task exports it as `agent_runner_process_threads`.
  A task that fails because no thread could be started (also as a
  cause) logs `task_failed … reason=threads_exhausted` and `runner.alert threads_exhausted task= threads=`.
- Internal supervisor: the daemon runs named tasks (`sync`, `ws`, `reconcile`, `vm-pool`, `vm-idle`, `guestlink`
  per VM - the journal loop in order and beside it its priority lane, which hands the calls a session waits for
  (`operation.request`, `platform.query`, `workvm.call`, `hub.relay`) to their handlers at once, after the start of
  their turn; the alarm `runner.alert read_slow` above 30 s; HOT-46 -, `executor`, `metrics`, `self-check` (below), `quota`, `requests`, `catchup`, `retention` – every 10 min, batches of 5000 rows,
  §2.3; `loop-watch` – HOT-40: a stalled event loop is logged once per stall with the frames that block it,
  `runner.loop stalled seconds=<s> at=<frames>`, then `runner.loop resumed`; HOT-49: a stall above one second also
  writes `runner.alert loop_stalled seconds=<s> at=<frames>` once per stall, counted in
  `agent_runner_device_loop_stalls_total`, 08-monitoring.md §5).
  A task that raises is restarted with backoff
  1 s → 30 s; the log line `runner.supervisor task_failed` names the place of the failure (type, closed code, errno
  name, innermost frames; never the message, `agent_runner.failplace`).
  More than 10 restarts in 60 s of the same task
  raise the alarm `runner.alert task_failing name=<task>` once and the task stays in its restart (30 s backoff) while
  the daemon and its other tasks go on; more than 20 failures within one hour of wall clock raise it as well (a task
  that runs longer than 60 s before each failure); `runner.alert task_recovered` ends it after the window of that
  rule without failure (HOT-59, decisions/HOT-59.md).
  Once the supervisor returned (7 s), the daemon gives running teardowns 1 s, cancels
  the asyncio tasks outside it, closes its pool and ends 10 s later at the latest whatever still runs
  (`ExitWatchdog`, its thread started before the event loop, so it needs no new thread when it is armed), so the
  service manager can always restart it: normally within the 10 s below, at the latest
  about 17 s after SIGTERM (a `limactl` call still running in a thread), before launchd's own kill at 20 s.
  Task `self-check` (`agent_runner.selfcheck`): every 15 s the daemon starts a thread, opens a pipe and starts
  `/usr/bin/true` in its event loop's thread.
  A refusal of the system (`threads`: `can't start new thread` while the
  process holds at least 90 % of its own limit, `kern.num_taskthreads` read once with `/usr/sbin/sysctl`, or when that
  limit is not known - another system, or unreadable on macOS, logged once as `runner.selfcheck thread_limit=unknown`;
  `threads_in_system`: the same below the 90 %; `open_files`: `EMFILE`; `open_files_in_system`: `ENFILE`; `processes`:
  `EAGAIN` of its `posix_spawn`, or the spawner's full process bound, `spawner.SpawnRefused` `process_limit`) counts
  `agent_runner_device_self_check_failures_total{reason}` and raises the pass alarm
  (`failplace.PassAlarm`: `runner.alert pass_failing area=selfcheck pass=probe reason=<reason>` once, `pass_recovered`
  after three passing rounds in a row).
  The process bound (`agent_runner.spawner.RUNNING`, inventory item VM-58) lets at most 256 helper processes of the runner run at once; a start beyond waits at most 10 s for a place (on the thread of a running event loop not at all) and is then refused with `spawn_refused process_limit` and the log line `runner.spawn refused reason=process_limit running=<n> limit=<n> program=<name>`.
  For the self-check that refusal is `processes`, a limit outside the process: the alarm, never a restart.
  Every round first reads the memory the process costs now
  (`agent_runner.procmem`: its physical footprint on macOS, its resident size on Linux): above 4 GiB it counts as
  `memory` and the probes do not run (2026-12-04: a daemon of 5.8 GiB stalled its event loop
  on every `fork` and full garbage collection for 1.5 to 2.2 s, and operations of sessions stayed pending for a quarter
  of an hour until a person restarted it).
  When a limit of the process itself (`threads`, `open_files`, `memory`) is
  still refused one minute after the first refusal, the daemon writes `runner.alert self_restart reason= failed_s=`,
  stores the restart (`runner.sync_state` key `self_restarts`, exported as `agent_runner_device_self_restarts_total
  {reason}` by every later daemon) and stops like on SIGTERM but exits 75 (`Supervisor.restart`, `runner.supervisor
  restart_requested`; when closing the event loop then fails for want of a thread, `runner.loop_close_failed` and the
  code stays 75); launchd's `KeepAlive` starts a new process.
  At most three such restarts within an hour; one more
  writes `runner.alert self_restart_held` instead.
  On 2026-12-02 the daemon reached the per-process thread limit and
  every work VM step failed for 27 minutes until a person restarted it.
  A limit outside the process
  (`threads_in_system`, `open_files_in_system`, `processes`) and any other failure only raise the alarm and never
  restart the daemon (HOT-59), with one exception: the watchdog of the task `metrics` (08-monitoring.md section 2)
  asks the same check for a restart (reasons `metrics_stuck`: a sampling round that did not end 10 s after its cancel;
  `metrics_stalled`: three rounds in a row cut after 60 s, whose worker threads may still hold the shared executor),
  because only a new process clears such a hang (2026-12-11: textfile and device report stopped for 79 minutes), and
  so does the task `vm-class` (reason `vm_class`: the hub named another class of the device, §1.3 `decisions.vm_size.cpus`); it
  takes the same log line, record, counter and bound of three an hour (a held one writes `self_restart_held` once
  per reason; the watchdog then pauses its rounds, `runner.alert metrics_paused`, and asks again every 15 s).
  The reconcile step `decisions` asks the same way when the hub's decisions change (reason `decisions`, `runner.decisions changed leaves=<n> names=<leaf>,…`), with the same log line, record, counter and bound.
  It asks for no restart when only `idle.session_s` or `idle.vm_s` changed (`decisions.READ_AT_USE`): they are read at each use, and the hub shortens them while sessions wait for room (ADR-4588).
  The restart counts once it is stored; one whose record failed (`runner.selfcheck
  save_failed`) still happens but is not counted by the next daemon.
  A planned restart (reasons `vm_class` and `decisions`) waits while a session starts or resumes, for at most 20 minutes, and while `image build` or `workvm image build` runs beside the daemon, for at most 2 hours (`check.PLANNED_WAIT_S`).
  It writes `runner.selfcheck restart_waits reason=<reason> for=session_start|image_build` once per wait, `restart_wait_over` when the time is up and the restart comes all the same.
  Each limit counts from the moment the restart first met that kind of work, also when the kinds take turns; a restart nobody asked for during 5 minutes begins its wait anew (`check.WAIT_LEFT_S`).
  A start counts from the moment it is scheduled.
  A build holds a shared lock on `$AGENT_RUNNER_HOME/image-build.lock` while it runs (`vm.building`), because it needs the store the daemon stops at its end.
  It takes that lock behind the gate `$AGENT_RUNNER_HOME/image-build.gate`.
  A daemon that decided a planned restart keeps the gate closed until its process ends, also when the time for a running build is over, so a build begun meanwhile waits at the gate and says so on stderr.
  While a build passes the gate the daemon decides no planned restart and asks again.
  Then it waits until the next daemon has the store, at most 60 seconds (`building.NEXT_DAEMON_S`), and uses that store; a build that took the store first would hold the next daemon up until its end.
  Once a restart is decided or the daemon stops, it starts no session of the device state any more (`start_left`): the session stays `requested` and the next daemon starts it.
  A restart for a fault of the process waits for nothing.
  When the daemon fails after it decided to end,
  its exit watchdog stays armed.
  The passes of the tasks `workvm`, `workvm_guard`, `workvm_health`, `workvm_disk`, `workvm_placed`, `workvm_untaken`,
  `vm-pool` and `vm-idle` catch a failure per VM, pool entry and instance (`runner.workvm step_failed`) and per pass
  (`pass_failed`); the first failure of a pass raises `runner.alert pass_failing` once, also one of the whole device
  such as `errno=EMFILE`.
  A deletion that `workvm_untaken` runs beside its pass counts for every round after its failure until that VM is gone.
  The start reconciliation runs once per daemon, not again after a restart of the task; a
  leftover whose step failed is tried again in the next round.
  SIGTERM: stop accepting work, mark running sessions as they are (VMs keep running), flush outbox, exit 0
  within 10 s. The start after it ends no VM and no session, also when `decisions.vm_size.cpus` changed in between
  (§3.3.2; test `tests/platform/runner/vm/test_placement.py::test_a_restart_of_the_runner_ends_no_session`).

### 1.2 CLI

- Command: `agent-runner enroll --hub URL (--code CODE | --code-file PATH) [--platform]`
  - Purpose: §2.1; `--code-file` reads the code from a file (at most 4 KiB), so it never appears in an argv (§16)
- Command: `agent-runner run [--account-shared]`
  - Purpose: foreground daemon (development, tests, launchd target); `--account-shared` (written by an own device's plist) says the account is the Mac owner's, so the owner's own session counts in the daemon's process limit (`rlimits.bound_runner`)
- Command: `agent-runner status [--json]`
  - Purpose: identity, hub connection, outbox backlog, VMs (per VM `cordoned=no|cordon|replace|cordon,replace`: closed for new sessions, §3.3), sessions, pool, capacity;
    per golden version `runner.status.golden` (guest version, state, VMs, `supported` against the runner's minimum guest stand, role `current`/`previous`/`unused`/`kept`, bytes of its instance) and the sum `runner.status.goldens` (count, bytes, unused, unused bytes, `min_guest`, `vms_unsupported`; HOT-38, §3.9)
- Command: `agent-runner doctor`
  - Purpose: checks: Lima ≥ 2.3, vz available, golden ready, Landlock ABI in golden (from build record), PostgreSQL, the daemon's store connections (`store_connections`: ok `free`, warn `saturated` when every connection of its pool is busy, warn `outbox_lock_waits` when 4 or more wait for the outbox lock - its key only, no other advisory lock; value `busy=<n>/<size>,lock_waits=<n>`;
    HOT-40), login command on the host (`login_cli`: `LOGIN_ARGV[0]` resolved like §11.2; for the default command its `--version`, with a time limit and the login's allow-list env, equals the golden's Claude Code pin, else warn `version_mismatch`; missing or not executable: fail `login_cli_missing`;
    details in `runbooks/runner-installation.md` §4), Codex's login command (`program_login_cli`: the installed pinned build at `<payload>/host/bin/codex`, an absolute path fixed in the code, no setting;
    checked as `login_cli` against the golden's `codex` pin; missing or failing: fail `program_login_cli_missing`, but missing on a device without the login browser (stripped, rule E-62): ok `stripped`; §10.2b), what of a credential function is left on the device (`hardware_only`, rule E-62, ADR-538 §6:
    ok `clean`, warn `credential_functions` naming each credential setting set in the environment or the installed plist, each login program (`claude`, `codex`) in the daemon's `PATH` or the directory of Codex's fixed login command, the `login` extra, the Chromium of the login,
    each credential table of the store with a row and `store:unknown` for a store that exists but cannot be read; never a value;
    it stays a warning until the strip, ADR-538 P6, removes `login_cli`), hub reachability and pinned key, textfile dir writable, the retired settings of the operator's token files (`operator_subscriptions`: ok `off`, warn `token_files_ignored` with the value `replaced_by_further_subscription_use_pool` while one of them is set;
    ADR-538 §5a), clock skew < 5 s against hub time (`clock`: how far the `hub_time` of the signed state answer lies outside the round trip of its request, so the time the hub takes to build and send the answer is no skew; a clock that is off counts with its skew less at most the round trip;
    fail `skew_seconds`), the operator's GitHub token file (`operator_github`: ok `off`/`usable`, warn with the reason; §11.4), the volume of the work VM slot homes (`workvm_volume`: ok `off`/`self`/`mounted`, fail `not_mounted`, warn `fstab_missing`;
    `13-work-vm.md` §6.1, HOT-25), the launchd limits of the service (`service_throttle`: ok `interactive` or `no_service`, warn `throttled` with the `ProcessType` or `default` while the installed plist lacks `ProcessType=Interactive`; §1.1, HOT-61), the open files of the daemon (`open_files`: ok `enough`, fail `too_small` when the soft limit of its last start is below its need, warn `unknown`;
    value `limit=<n>,need=<n>`; §1.1, HOT-61), the work VM start queue (`workvm_queue`: ok `empty`/`moving`, fail `stuck` while a work VM request has waited longer than 60 s, warn `unknown`; value `waiting=<n>,oldest_s=<s>`, for `stuck` also `,granted_s=<s>` - the seconds since the queue last granted a request its VM, `none` before the first, a fact the runner release's preflight judges (ADR-953);
    the release's operational check, `13-work-vm.md` §7), the guest stand of the VMs (`guest_stand`: ok `supported` with the VM count, warn `guest_unsupported` with the VMs below the minimum while the current golden reaches it) and the disk of the goldens (`golden_disk`: ok `measured` with the MiB of all golden instances, warn `unused` with the goldens the clean-up removes; HOT-38, §3.9)
  - Also the stopped VMs a cause keeps from the switch to the newest golden (`stopped_vms`, `doctor/storage.py`; §3.6): ok `none`, ok `held` while no cause is older than the hub's `decisions.vm_held_warn_s`, warn `held_too_long` otherwise.
    Its value names the VMs, their bytes, the hub's figure, per cause the VMs and the oldest `since`, and the goldens only these VMs keep with their bytes.
    It warns `after_unknown` while VMs are held and the hub sent no figure, because the device has none of its own (rule E-76), and `unknown` while the store cannot be read.
    It deletes nothing: a VM with unsaved work (`workspace_incomplete`) stays until the work is pushed or its session ends.
  - Also the room of the device's disk (`disk_room`): ok `room` while the measured free space less the reserve takes the larger of one more VM start and the build of a golden, warn `low` when it does not, warn `unreadable` when the volume cannot be measured; value `free_mib=<n>,room_mib=<n>,needed_mib=<n>,build_mib=<n>`.
    The need above `room_mib` is the one that is not met.
    `needed_mib` is the figure of the last check before a start (`vm/diskfit.py`, §3.4), which also refuses the VM that replaces one of an older golden.
    `build_mib` is the whole disk `agent-runner image build` gives its VM (`vm/golden.py`, `BUILD_DISK_GIB`): the row of one core of the size table, so the check has no figure of its own.
- Command: `agent-runner image build [--claude-version V]` / `image list` / `image retire VERSION`
  - Purpose: §3.1
- Command: `agent-runner pool status`
  - Purpose: pool VMs and refill state
  - Since ADR-1824: also the state of the hub's switch `warm_vm_pool` the daemon applied last (`warm=on|off|unknown|unreadable`; `refill=off` while it is off or unreadable, `held` while it is unknown)
- Command: `agent-runner vm replace VM_ID`
  - Purpose: replace one workgroup VM on purpose: stores a request (`runner.vm_replace_request`) that the daemon carries out with the steps of §3.6 (idle sessions paused, final checkpoints, stop, delete) – never while a session on it works; answers `working`/`paused`; refused `vm_not_replaceable` for an unknown, deleted, pool or task VM (HOT-38, §3.5);
    paused sessions get a fresh VM of the newest golden, left stopped until a resume; a VM without them gets none (`vm.golden_retired`), and the workgroup's next session start makes its VM;
    from the request until it is carried out or ends the VM is closed for new sessions like `vm cordon`
- Command: `agent-runner vm cordon VM_ID` / `agent-runner vm uncordon VM_ID`
  - Purpose: close one workgroup VM for new sessions, or open it again: stores the VM in `runner.vm_cordon` (a VM closed already keeps its time) or removes it; the placement passes the VM over for every new session (§3.3 "Closed VMs"), the sessions on it are not touched and the VM drains; the state survives a restart of the runner and ends by itself once the VM is deleted or replaced;
    answers `runner.vm.cordon vm_id= state=cordoned` / `runner.vm.uncordon vm_id= state=open|replace` (`replace`: a requested replacement keeps it closed) with `working`, `resting` and `children` (the sessions on the VM now); refused like `vm replace` (`vm_id_invalid`, `vm_not_replaceable`, `store_unavailable`; ADR-075 addendum 10)
- Command: `agent-runner operations drain [--wait S]` / `agent-runner operations resume`
  - Purpose: before a planned restart (a release, ADR-618): `drain` sets the drain marker (`runner.sync_state` `operations_drain`, the UTC time it began) under an exclusive advisory lock and waits up to `--wait` seconds (default 300, at most 900) until no operation is `executing`;
    the types of `drain.RESUMABLE` (`test.run`, `subagent.request`, `subagent.instruct`) are left out, since the next daemon takes them up again (§12 step 6);
    from then on no executor but that of a new `test.run` starts (§12 step 6), also across the restart, until `resume` removes the marker or it is older than 1200 s; answers `runner.operations.drain state=drained executing=0 waited_s=<n>` (exit 0) or `state=busy executing=<n> waited_s=<n> types=<…> oldest_s=<n>` (exit 1) and `runner.operations.resume removed=yes|no`;
    refused `store_unavailable` (`operations/drain.py`, `operations/cli.py`)
- Command: `agent-runner service install` / `service uninstall`
  - Purpose: §1.1
- Command: `agent-runner uninstall [--keep-identity]`
  - Purpose: stop service, delete VMs created by the runner, delete store; identity only without the flag

Output: one line per fact with fixed prefixes (`runner.status …`), JSON with `--json`; never secrets, tokens or
decrypted content (repository rule).
Exit codes: 0 ok, 1 failure, 2 usage; `run` also 75 (`EX_TEMPFAIL`): the daemon
ended itself for a restart (`self-check`, §1.1).

### 1.3 Configuration (`AGENT_RUNNER_*`, fail-closed)

Loaded once at start; a missing required or invalid value exits with `config_invalid <NAME>` (no value echoed).
The former fixed numbers of what may run at once - `SESSIONS_PER_VM`, `MAX_VMS`, `WORKVM_SLOTS`,
`WORKVM_MAX_PER_TASK`, `WORKVM_MAX_PER_OWNER` and `WORKVM_MAX_PER_ORG` - no longer exist (ADR-075 addendum 2): set
in an older `runner.env` they are ignored, never `config_invalid`, and the start names each once
(`runner.config.ignored name=<NAME> reason=fixed_limit_removed`).
The device admission (§3.8) decides by free RAM,
CPU and disk.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §6 (rule [E-62](../KONZEPT.md#e-62), step P6): the
> credential settings in the table below (`OPENROUTER_KEY_FILE`, `OPENROUTER_MANAGEMENT_KEY_FILE`,
> `DFX_KEY_MAX_HEADROOM_USD`, `DFX_KEY_MAX_PER_ORG`, `DFX_KEY_MAX_KEYS`, `DFX_KEY_MAX_USD_PER_DAY`,
> `OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS`, `OPERATOR_GITHUB_ORG`, `LOGIN_ARGV`,
> `SUBSCRIPTION_LOGIN_ARGV`, `LOGIN_AUTOMATION`, `LOGIN_SANDBOX`, `CLAUDE_TOKEN_URL`, `CLAUDE_OAUTH_CLIENT_ID`,
> `ANTHROPIC_USAGE_URL`, `GITHUB_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_APP_SLUG`, `MODEL_UPSTREAM_ANTHROPIC`,
> `MODEL_UPSTREAM_OPENROUTER`, `GITHUB_API_URL`, `GITHUB_WEB_URL`, `MAC_MDM_COMMAND`) become settings of the central executor and are
> refused on a runner device of the platform with `config_invalid <NAME>`; the platform install profile no longer
> installs the `login` extra or sets `LOGIN_AUTOMATION`.
> Devices of an organization keep the settings they use until
> open decision D-538-1 (ADR-538 §6, recorded exception).
> The table describes the state built today.

> The device's former settings of sizes, times, pools and limits are the hub's decisions since ADR-820 (rule E-76,
> work package WP-00): the device state's `decisions` (03-api.md §6.1, `agent_runner.decisions`) - `vm_size` (the
> session-VM pool and the golden, formerly `VM_POOL_CPUS`), `idle` (`SESSION_IDLE_SECONDS`, `VM_IDLE_SECONDS`,
> `WORKVM_IDLE_SECONDS`, `WORKVM_KEEP_STOPPED_SECONDS`, `BROWSER_IDLE_SECONDS`, `MAC_IDLE_SECONDS`,
> `MAC_LOST_SECONDS`), `queue` (`WORKVM_QUEUE_SECONDS`, `MAC_QUEUE_SECONDS`), `pool` (`POOL_SIZE`,
> `WORKVM_POOL_SIZE`, `TEST_POOL_EMPTY`), `workvm.max_size` (`WORKVM_MAX_CPUS`), `context` (`CONTEXT_INTERVAL_SECONDS`,
> `CONTEXT_WORKSPACE_MIB`, `CONTEXT_TRANSCRIPT_MIB`, `CONTEXT_WAIT_SECONDS`), `log_max_mib`, `browser`
> (`BROWSER_LIVE_MAX_KBPS`, `BROWSER_SEARCH_URL`) and `guest_operator_root` (`GUEST_OPERATOR_ROOT`).
> The hub stores
> them per device (platform default, default per device kind, override per device; `hub.device_decision`).
> The runner
> reads none of these variables any more and holds no default: a set one changes nothing and is named once at the
> start (`runner.config_moved name=<NAME>`, `config.MOVED_TO_HUB`); a value the hub has not sent refuses the work
> that needs it (`decision_missing <field>`), and running work is left alone.

- Name: `HOME`
  - Default: `~/.local/share/agent-runner`
  - Notes: 0700
- Name: `HUB_URL`
  - Default: required
  - Notes: `https://` (tests: `http://127.0.0.1…` allowed only with `AGENT_RUNNER_TEST_MODE=1`)
- Name: `PLATFORM_ROOT_KEY`
  - Default: required
  - Notes: b64u Ed25519 public key
- Name: `VM_DISK_GIB`
  - Default: retired
  - Notes: no longer read: the disk of every VM is 15 GiB per core (ADR-1085 D3), so a workgroup VM of 4 cores has 60 GiB.
    A golden is built with the disk of one package (15 GiB) and each clone grows it to the disk of its cores (`--set .disk`); a golden built before with a larger disk cannot give a VM of fewer packages than its disk holds, until it is built again.
    A left-over setting is accepted and reported once at the start (`runner.config_ignored name=VM_DISK_GIB`); the billing of a VM's disk (`billing.meter`) names 15 GiB per core.
- Name: `VM_DISK_FREE_MIN_MIB`
  - Default: 5120
  - Notes: a running workgroup VM takes a new session or a resume that may go elsewhere only while its guest's root file system has at least this free; below it the placement passes it over as `disk` and the alert `vm_disk_low` fires (§3.3.1, ADR-539; 256-1048576).
    Measured as the guest reports it: the free blocks including the 5 % ext4 keeps for root, so 5 GiB of 20 leave the sessions about 4 GiB.
    Keep it below 30 % of `VM_DISK_GIB` plus that 5 %: the guest frees space from there on (§6.3), so it frees before the placement closes the VM
- Name: `MEMORY_RESERVE_MIB`
  - Default: empty = the host's base need, 4 GiB
  - Notes: the host's own need excluded from the VM budget; the same on every device, platform and own; each VM adds its host share when it is admitted (§1.3.1); a number replaces the base need
- Name: `VM_LOAD_MAX_PERCENT`
  - Default: 85
  - Notes: a running workgroup VM takes one more session only while its own free resources last, measured before every placement: its 1-minute load per vCPU is at most this (10–100) and its free RAM is enough (§3.3.1, `vm.room`)
- Name: `CPU_LOAD_MAX_PERCENT`
  - Default: empty = about 1–2 cores stay free
  - Notes: the busy share of the cores up to which the device admission (§3.8) starts a work, browser, test or CI VM: the rest of the cores is the host's reserve, which such a VM leaves idle (with 1 core more for a session's start); the VM of a session the hub placed passes no CPU check (ADR-819 §8), the warm pool is refilled while 1 core is idle;
    a work VM waiting in the queue is held back by it only while another start boots (§3.7: the starts go one after the other at the host's pace).
    Empty leaves an eighth of the cores, at least 1, at most 2, for macOS, the runner and the VMs' input and output (`vm.capacity.host_cpu_ratio`, at least half the cores admitted); a number (10–400) replaces the rule, 100 and above keep no reserve
- Name: `TEXTFILE_DIR`
  - Default: empty = textfile sink off
  - Notes: node_exporter textfile directory (08 §3)
- Name: `MODEL_CATALOG`
  - Default: packaged `model-catalog.json`
  - Notes: §10.5
- Name: `OPENROUTER_KEY_FILE`
  - Default: empty
  - Notes: platform devices only; file 0600; refused on org devices (`config_invalid`).
    This key and the operator's GitHub token file below live on one device's disk: Contradicts [E-50](../KONZEPT.md#e-50) (everything stored centrally), open in [KONZEPT part D](../KONZEPT.md#d-offen)
- Name: `OPERATOR_SUBSCRIPTION_DIR` / `OPERATOR_SUBSCRIPTION_ORGS`
  - Default: retired on 2026-12-27
  - Notes: they named the operator's token files and the organizations that might use them; a token file is no subscription any more (ADR-538 §5a).
    A value is accepted without a check on every device and has no effect: the daemon logs `config_ignored` with the name and the reason `replaced_by_further_subscription_use_pool`, and `doctor` warns (`operator_subscriptions`).
    The operator's subscriptions are further subscriptions with `use: pool`, released by `org_operator_subscriptions` of the platform log ([operator-subscriptions.md](../runbooks/operator-subscriptions.md))
- Name: `OPERATOR_GITHUB_TOKEN_FILE` / `OPERATOR_GITHUB_USERS`
  - Default: empty / empty
  - Notes: the operator's own GitHub token (absolute path) and the operator's user ID (exactly one UUID; more is `config_invalid` `OPERATOR_GITHUB_USERS:one_user_only`, HOT-14); both or neither, platform devices only, refused on org devices (`config_invalid`); the file is checked at each read (§11.4, KOR-27, ADR-053)
- Name: `STORE_CONNECTIONS`
  - Default: empty = one per daemon task plus one per GiB of the host's memory (at least 32) for the sessions' work
  - Notes: HOT-40: the daemon's connections to its store (8–1000; at least 12 are opened), a quarter of them (at least 8) a read lane for the sessions' reads (HOT-42);
    no fixed share - the platform device of 512 GiB takes 512 for the sessions, and the daemon starts its own cluster with the `max_connections` this needs (one restart of the cluster at the daemon's start, `store.cluster.ensure_connections`); 8 writer connections stay open while quiet, and a request waits up to 30 s for a connection (20 s on the read lane;
    no queue, a wait is a bug) before `PoolTimeout`, which raises the alert; session starts and resumes are counted, never held back (`sessions.gate`, metric `agent_runner_device_session_starts`; HOT-42, owner 2026-12-01: a wait for a place while the host has reserves is a bug);
    never more than the server admits (`max_connections` less its reserved connections and 6 for the commands beside the daemon; a capped size is logged `runner.store pool_capped`); the transactions of the session area write their outbox items right before their commit, so they hold the outbox lock only for those statements (`sync.outbox.deferred`);
    `doctor` check `store_connections`, metrics `agent_runner_store_connections*`
- Name: `RELAY_URL` / `RELAY_LISTEN`
  - Default: empty / empty
  - Notes: ADR-538 §3a, a central executor only (refused on org devices; both or neither): the base URL at which the guests reach its central model relay (`https://…/relay/v1`, named in every grant it issues) and the `host:port` the relay listens on behind the host's TLS front (§10.2a)
- Name: `ARCHIVE_URL`
  - Default: empty
  - Notes: ADR-538 §4b point 3, a central executor only (refused on org devices): the `https` URL of its archive channel (printable ASCII, at most 2048 characters, also in test mode), which it reports to the hub in the outbox item `central_channel` (§10.6b)
- Name: `ARCHIVE_LISTEN` / `ARCHIVE_TLS`
  - Default: empty / empty
  - Notes: D-538-6, pull request #1632, a central executor only (both or neither, only with `ARCHIVE_URL`, refused on org devices): the `host:port` its archive channel listens on with its own TLS front, and the directory with that front's `cert.pem` and `key.pem` for the name of `ARCHIVE_URL`.
    While one is missing or the TLS material does not load the executor announces no `central.builds` (`agent_runner.central.buildseams.channel_ready`)
- Name: `CENTRAL_BUILDS`
  - Default: retired on 2026-12-28
  - Notes: it turned the image builds of a central executor on; the hub's feature switch `central_builds` decides them now (ADR-538 §4c point 12), and the executor announces `central.builds` by its archive channel alone.
    A value is accepted without a check on every device and has no effect: the daemon logs `config_ignored` with the name and the reason `decided_by_hub`
- Name: `BUILD_CREDENTIALS_SOCKET`
  - Default: empty
  - Notes: amendment of #1632, a central executor only (refused on org devices), an absolute path: the secrets socket of the executor's own device, DFX's per-device mechanism of the operator's per-device secrets repository (one age file per value for the attested YubiKey of that device, served as `NAME=value` lines).
    An external image rule reads its credentials there at each step, into memory only (`agent_runner.central.credsocket`); unset, or a socket that is missing, no socket, of another owner, open to others or does not answer, refuses every step of such a rule, which never falls back to a central secret.
    While the archive channel is set up and the socket passes those checks, the executor announces `central.builds.socket`, by which alone the hub gives it an external rule
- Name: `MAC_MDM_COMMAND` / `MAC_OPERATORS`
  - Default: empty / empty
  - Notes: ADR-325 §6a/§6b: the operator's MDM connector (absolute path of a file; verbs and answers in 17-dedicated-mac.md §6), without one every MDM erase fails and a box cabled for DFU is restored instead; the user IDs (comma-separated UUIDs) that may ask this device for a DFU restore (`mac.restore`)
- Name: `CONTEXT_CACHE_MIB`
  - Default: 20480
  - Notes: the size cap of the local encrypted checkpoint cache `<home>/contexts/`, a bound of the device's own disk (KOR-33); the interval and the other limits of a checkpoint are the hub's decisions (below)
- Name: `OPERATOR_GITHUB_TOKEN_FILE` / `OPERATOR_GITHUB_USERS` / `OPERATOR_GITHUB_ORG`
  - Default: empty / empty / empty
  - Notes: the operator's GitHub token (absolute path), the approved user IDs (comma-separated UUIDs) and the organization that owns the operator's account (an org UUID, KOR-47, ADR-078 §7); the file needs the users or the organization, each of them needs the file; platform devices only, refused on org devices (`config_invalid`); the file is checked at each read (§11.4, KOR-27, ADR-053)
- Name: `GITHUB_CLIENT_ID`
  - Default: required for the device flow
  - Notes: public client ID of the GitHub App; users approved for the operator's GitHub account (§11.4) connect without it
- Name: `GITHUB_OAUTH_CLIENT_ID`
  - Default: empty
  - Notes: public client ID of the OAuth App (device flow enabled, no secret) whose device flow "Connect GitHub" prefers (scopes `repo workflow`; KOR-65, ADR-077); without it the GitHub App's
- Name: `GITHUB_APP_SLUG`
  - Default: empty
  - Notes: URL name of the GitHub App (`https://github.com/apps/<slug>`), for the install link of a held operation's next step (KOR-65)
- Name: `GITHUB_API_URL` / `GITHUB_WEB_URL`
  - Default: `https://api.github.com` / `https://github.com`
  - Notes: doubles in tests
- Name: `MODEL_UPSTREAM_ANTHROPIC` / `MODEL_UPSTREAM_OPENROUTER`
  - Default: `https://api.anthropic.com` / `https://openrouter.ai/api`
  - Notes: doubles in tests
- Name: `ANTHROPIC_USAGE_URL`
  - Default: `https://api.anthropic.com/api/oauth/usage`
  - Notes: quota polling
- Name: `LOGIN_ARGV`
  - Default: `["claude","setup-token"]` (JSON array)
  - Notes: login-CLI double in tests; the default needs Claude Code on the host at the golden's pin (doctor `login_cli`); moves to the central executor (ADR-538), doctor `hardware_only` names it while set
- Name: `SUBSCRIPTION_LOGIN_ARGV`
  - Default: `["claude","auth","login","--claudeai"]` (JSON array)
  - Notes: the full login of a further subscription (§11.6, ADR-092); `--email <address>` is appended when known
- Name: `CLAUDE_TOKEN_URL`
  - Default: `https://platform.claude.com/v1/oauth/token`
  - Notes: token endpoint of the renewal of further subscriptions (§10.6, ADR-092); loopback `http` only in test mode
- Name: `CLAUDE_OAUTH_CLIENT_ID`
  - Default: `9d1c250a-e61b-44d9-88ed-5944d1962f5e`
  - Notes: client ID of that renewal (the pinned Claude Code's)
- Name: `LOGIN_AUTOMATION`
  - Default: `on` for platform devices (platform install profile), `off` for org devices
  - Notes: `on` enables §11.3 (needs the `login` extra; the platform install profile includes it)
- Name: `APPROVAL_GATE`
  - Default: `off`
  - Notes: `on` runs the approval gate of ADR-871 (daemon task `github_approval_gate`) on this device; set it only on the one central executor of an environment; refused (`config_invalid`) on an organization's device
- Name: `LOGIN_SANDBOX`
  - Default: `vm`
  - Notes: where §11.3 drives its browser (ADR-100 §3): `vm` – a login VM per login (the work VMs, scope `login`); `process` – a Chromium process of the device per login (devices without work VMs, the hermetic end-to-end topology)
  - Container: `container` – one container per login on the central executor's Linux aarch64 host, the only setting that admits a Linux host, refused on macOS (ADR-538 §2, central-executor.md §2)
- Name: `LOGIN_CONTAINER_IMAGE`
  - Default: unset
  - Notes: the local image ID `sha256:<64 hex>` of the login containers; required with `LOGIN_SANDBOX=container`, refused (`config_invalid`) without it
- Name: `GOLDEN_TEMPLATE`
  - Default: `images/golden.yaml` of the checkout
  - Notes: the build also reads `images/`, `src/agent_guest/` and `contracts/` next to the template; missing → `golden_source_missing` (KOR-03)
- Name: `TEST_MODE`
  - Default: `0`
  - Notes: allows loopback HTTP and double upstreams; MUST be `0` in production (doctor warns)

#### 1.3.1 Host reserve: base need plus a share per VM (ADR-075 addendum 4)

Measured on the platform device (macOS host, 512 GB RAM, 9 running VMs, under load, 2026-11-26); every process
without the VMs together about 7.2 GB:

| Part | Measured | Grows with |
|---|---|---|
| `limactl` (the Lima helper of each VM) | 1.96 GB for 9 VMs, about 0.2 GiB each | the number of VMs |
| PostgreSQL of the runner store | 1.73 GB (resident size of all its processes) | connections, not RAM |
| Runner (`python`) | 0.23 GB | - |
| All macOS services | about 1 GB | - |
| Wired memory | 6.6 GB | the RAM size and the number of VMs (the guests' memory is wired by the hypervisor and is part of each VM's own memory) |

So the host reserve is no share of the RAM but a small base need plus a share per VM:

    budget_mib     = physical RAM − base need               base need = HOST_BASE_MIB = 4096 (MEMORY_RESERVE_MIB replaces it)
    promise of a VM = its memory + VM_HOST_MIB              VM_HOST_MIB = 208 (1.96 GB / 9 VMs)

There is no count of VM slots (ADR-364): admission follows the memory the host really has free (§3.4).

- The base need covers macOS (about 1 GB), the store (1.73 GB) and the runner (0.23 GB) - about 3 GB measured, 4 GiB
  with a margin - and is the same on every device, platform and own; a Mac mini of 32 GB keeps 28 GiB for 3 VMs of
  8 GiB, the 512 GB platform device 508 GiB for 61.
- The runner stays near what a fresh daemon of its device holds - the 0.23 GB of the base need above, about 400 MiB
  on the 512 GB platform device, whose pools scale with the host (382 MiB right after a restart on 2026-12-04) - only
  while its store connections give back what a large message made libpq hold:
  libpq keeps a connection's buffers at the largest message it ever carried, and the pool hands out its connections in
  turn, so every connection of a large pool ends up holding the largest messages of the device (2026-12-04: a pool of
  about 550 connections, 5.8 GiB after 2 h 38 min).
  A connection that carried a message above 512 KiB (a statement's
  parameters, a row) is therefore retired on its return and replaced by a fresh one (`agent_runner.store.pool`, metric
  `agent_runner_store_connections_retired_total`); above 4 GiB the daemon restarts itself (§1.1).
  Not counted, and not
  reached by the daemon's statements today (the module names each): a row never fetched, JSON inside an array column,
  the statement text and values that are neither text nor bytes (numbers, arrays of numbers); the JSON of a named
  cursor's page counts toward the page's first row only, not toward the row that carries it.
- And only while an HTTP call leaves nothing behind.
  An answer of `httpx` and its stream hold each other, so the whole body of the request and of the answer stayed in
  memory until a full garbage collection, which counts objects (about 60 per call), not bytes: gigabytes could gather
  between two of them on a runner with many long-lived objects.
  Every module of the runner therefore takes `AsyncClient` or `Client` of `agent_runner.httpshare`, whose answers let
  their stream go when it is closed; `tests/platform/runner/test_httpshare.py` refuses httpx's own client and a call
  that is still held without a garbage collection.
  A failure named in a frame it passed keeps that frame and every body in it the same way.
  The packages that call other services and those of the credentials, prompts, placed runs and VMs therefore drop the
  name (`finally: del <name>`), and the operations pipeline keeps a copy of an executor's failure without its
  traceback; the same file checks both.
- Each VM's host share is counted by the device admission when the VM is admitted (§3.8): workgroup VMs (in the
  capacity, in flight and in a refused session's hold), work, browser and test VMs and pool entries
  (`vm.capacity.vm_footprint_mib`).
- The store's PostgreSQL runs with PostgreSQL's own defaults (`initdb`: `shared_buffers` 128 MB, `max_connections`
  100, `work_mem` 4 MB) except `max_connections`, which the daemon raises to what its pools need (HOT-42,
  `STORE_CONNECTIONS`; connections are opened on demand).
  The 1.73 GB is the resident size
  summed over its processes, in which the shared buffers count once per process that touched them.
  Measured with the
  same defaults (PostgreSQL 16 on Linux, 2026-11-26): idle 6 processes 64 MiB resident, 16 MiB proportional (what the
  cluster really holds); with 8 busy connections 14 processes 305 MiB resident, 50 MiB proportional.
  What the store
  really holds is therefore bounded by the 128 MB of shared buffers plus a few MB per backend; smaller buffers are not
  needed on a small device, and the base need of 4 GiB holds there too.
  (On macOS the per-process "Real Memory" or
  `footprint` gives the comparable figure.)

### 1.4 Files and store

Today's state that ADR-2020 removes: the runner's own PostgreSQL cluster on macOS goes with the runner (D-2020-3), and what a VM needs while the hub is unreachable it keeps inside itself (D-2020-4).

- `$AGENT_RUNNER_HOME/device.json` and `keys/device.key` (0600, `O_EXCL`, refuse symlinks; pattern of
  `agent_cli.keys.create_key`), `pg/` (own PostgreSQL cluster managed like `agent_cli.pg`: `127.0.0.1` only, own
  port file, `LC_ALL=C`), `golden/` build records, `log/`, `tmp/` (0700; per-operation scratch, wiped at start).
- Store authentication: the cluster accepts only the role `agent` with the cluster's own password over `127.0.0.1`
  (`scram-sha-256`, `pg_hba.conf` holds that one rule and nothing else).
  The password is random per cluster and kept
  in `pg/pgpass` (libpq password file, 0600), on the drive (file and directory entry) before the cluster depends on
  it; the store's DSN names that file, never the password (`password=''`: a `PGPASSWORD` of the environment is never
  used instead of the file).
  A new cluster is
  created with it (`initdb --auth=scram-sha-256`); a cluster of an older runner (`--auth=trust`) gets the password and
  the rule at its next start (a reload, no restart; `store.cluster.ensure_device_cluster`).
  Every start waits until
  the server answers logins, checks what it admits and ends only when it refuses a login without the password, so a start that stopped
  half way is finished by the next one.
  A cluster that needs its password and has lost `pg/pgpass` does not start
  (`store_unavailable`); it is never given a new password.
  `doctor` asks the running store the same question
  (`store.cluster.store_auth`) and fails `postgresql` with `store_auth` unless it asks for the password.
- Durable commits (HOT-25): a commit may already be on its way to the hub (outbox), so a power cut must not take it.
  On macOS `fsync` does not empty the drive's write cache (only `F_FULLFSYNC`), and PostgreSQL's default
  `wal_sync_method` there loses the last commits in a power cut.
  Every start of the store checks
  `wal_sync_method = fsync_writethrough` and sets it when it differs (`ALTER SYSTEM` and a reload, no restart: a
  command that opens the store beside the running daemon never stops its cluster), so new and existing installations
  run with it after their next start; a value that does not hold stops the daemon
  (`store_not_durable`).
  Other systems keep PostgreSQL's default.
- Users of the cluster: the daemon and every command that opens the store beside it (`status`, `doctor`, `image ...`)
  hold a shared lock on `$AGENT_RUNNER_HOME/store.lock` while they use it.
  A command that started the cluster stops it
  afterwards only when it then holds the lock alone, so it never stops the cluster of a daemon that started meanwhile
  (before: the maintenance run's `status` right after an installation stopped the starting daemon's cluster - a "fast
  shutdown request" - and the daemon ran without its store).
  The daemon holds the lock alone while it restarts an
  inherited cluster and starts its own (`restart_inherited` and the restarts for `max_files_per_process` and
  `max_connections`, `store.cluster.store_owner`): when a command uses the cluster at that moment it waits for it
  (`runner.store waiting reason=in_use`), and afterwards it holds the shared lock like every user.
  The daemon task
  `store-watch` asks every 5 s whether its own cluster runs and starts it again when not (`runner.store restarted`),
  then replaces the pool's broken connections.
  A probe whose start the runner refuses (`spawner.SpawnRefused`) is no
  answer: that round restarts nothing and logs `runner.store probe_refused reason=...` once per reason until the probe
  answers again.
  `pg_ctl status` ends after 10 s (`store.cluster.STATUS_TIMEOUT`, `StatusTimeout`); such a probe is no answer either and logs `runner.store probe_refused reason=timeout`, and at the daemon's start it is `store_unavailable`.
- Cost of the durable commits measured on a runner device (Apple silicon,
  internal SSD): one writer 0.10 → 3.8–4.8 ms per commit (≈ 9 600 → 210–260 commits/s), eight writers ≈ 16 000 →
  ≈ 1 100 commits/s through group commit.
- Schema `runner` (`02-data-model.md` §4).
  Scope keys are stored encrypted with the storage key and decrypted
  only into memory.

### 1.5 Reused legacy code (read-only imports, `00-overview.md` §5)

Imported: `agent_cli.pg` (cluster lifecycle), `agent_cli.keys.request_text`/`response_text` (signed requests and
response verification), `agent_cli.account_login` (its `Mailbox` value, built from the decrypted `mailbox` credential,
and its message helpers, read by the runner's own sign-in mail reader `login/mailcode.py`, §11.3; the legacy
`newest_magic_link` is not called).
Copied and adapted (new code under the 100 % gate): the usage parsers
`windows_snapshot`/`spend_snapshot` with the explicit window mapping of `00-overview.md` §5.
Patterns
copied with attribution: key-file writing, atomic 0600 writes, gapless `origin_seq` under advisory lock,
capped reconnect backoff, supervisor restart limits, env allow-list from `spikes/model-access/claude_run.py`.

## 2. Identity, enrollment, sync

### 2.1 Enrollment

`enroll` (org device, `04-crypto.md` §5.8): parse code → derive `invite_id`, `package_key`, `sk_inv` →
`POST /v1/invites/lookup` with the proof `lookup_sig` (`03-api.md` §4.1) → open package (failure
`invite_code_invalid`) → `GET /v1/device/logs` is not yet
possible, so the package `head` and the log returned by lookup (`log_head`) are verified with the anonymous
`GET /v1/orgs/{org}/log`-equivalent included in the lookup response for device invites → generate X25519 +
Ed25519, write `device.key` → build `accept` (`sig`, `inv_sig`) → `POST /v1/device/enroll` signed with the new
key → store package keys (`source=package`), pin `hub_key` from the package (TOFU is not used), write
`device.json`.
Platform device (§5.9): same key generation, `enroll_sig` over the canonical enrollment body,
state `pending_certification`; `run` polls `GET /v1/device/state` every 30 s until `active`.
Any failure leaves no partial identity (keys written last-but-one, `device.json` last; on error both removed).

### 2.2 Reconcile loop

Triggers: every WebSocket hint, every 30 s, after reconnect.
A run has two parts ([ADR-2928](../adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md), `reconcile/engine.py`).
The start part holds the steps up to the sessions and the subagents: the state, the logs, the keys, the assignments and what a session starts with.
It ends with the steps that follow the test runs and work VMs the hub placed on the device (`run_placements`, `work_placements`): they only begin or end tasks, and a placement the device does not confirm within its lease is lost.
The rest holds every other step, among them those whose work waits for a VM, a provider or GitHub (`workvm`, `mac`, the prompts, the central builds, the model accounts, the wipes).
While a rest runs, a hint that may announce a start (`session.start`, `reconcile`) begins the start part of the next run at once, and without a hint it begins after 30 s.
So a session's start waits for the start part before it at most, never for the rest.
Two start parts never overlap, and neither do two rests; the rest of an older run is left out once a newer one ended.
The teardown of a revoked device keeps both out (`Engine.exclusive`).

Steps (each idempotent):
1. `GET /v1/device/state` (desired state).
2. Logs: fetch new membership/platform log entries, verify (`04-crypto.md` §6.1/§6.2); on `log_rollback` or
   `log_fork` stop acting for that org, raise `runner.alert` and audit (`runner.log_rollback` / `runner.log_fork`), keep syncing other orgs.
3. Wraps: fetch, verify W1–W3, unwrap, store.
4. Assignments: compute added/removed workgroups → VM actions (§3.5).
5. Sessions: for every desired session not running locally in the desired state → act (§6); for local sessions
   not in the desired set → stop.
6. Prompts: deliver `pending_prompts` (§6.2) after verifying the prompt event (E1–E6, author `wg:write` at `lh` and,
   when the inbox received it, in the verified head); carry out each `interrupt_at` of a working session once (§6.3, CONTROL-DELIVERY).
7. Requests, pings, credential changes, rotation hints (devices never rotate; they only re-wrap per W2).
8. Telegram (ADR-706, §17.8; order 75, after `model` of the same order: steps of one order run by name): on the device of the newest main session with a device of a user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed), start, keep or stop the
   bridge of its owner's `telegram_bot` record; the polling itself runs outside the reconcile run.
9. Catch-up (§2.5; order 80).

### 2.3 Outbox, pull, WebSocket

- Hub connections (KOR-18): the signed client reuses an idle connection for at most 2 s (`KEEPALIVE_EXPIRY_S`),
  well below the hub's 120 s and the 5 s of common server defaults, so it never writes on a connection the hub is
  closing for idleness.
  A request that still fails on a **reused** connection before any byte of the answer arrived
  (`RemoteProtocolError`, `ReadError`, `WriteError`; no timeouts, no connect errors) is sent exactly once more with a
  new signature (time, nonce) and the same body (the pool drops the broken connection and takes a new or another idle
  one; a failure of the repeat is final); a byte-identical repeat is harmless for every
  device endpoint (`03-api.md` §1 Idempotency: outbox items by `origin_seq`, responses by `seq`, credential writes by
  the stored bytes, operations by `operation_id`, enrollment by its keys; reads have no effect).
  Failures on a new
  connection, after the answer began, and answers that do not verify are not repeated.
  A transport error names
  whether the connection was reused and the error class (`push_failed reason=… reused=yes|no cause=…`).
- Hub lanes (c92f3ca0): the signed client keeps two connection pools, `control` (the requests that steer the device:
  inbox, reconcile, responses, operations; 100 connections) and `bulk` (a body above 64 KiB and the chunks of a
  context in either direction; 8 connections), so large transfers never take the connections of the steering
  requests. httpx's timeouts bound each step of a request only, so every attempt also has a deadline (60 s `control`,
  300 s `bulk`; cause `DeadlineExceeded`).
  A lane that failed `hub_unreachable` 10 times in a row for at least 60 s
  probes the hub on a fresh connection (`GET /v1/device/state`, signed and verified, at most once a minute): when the
  hub answers, the lane's pool is built anew (`runner.alert hub_client_rebuilt`, audit `runner.alert`
  `hub_client_rebuilt`; closing the old pool and the report survive a cancelled request); when it does not,
  `runner.sync hub_probe_failed` and nothing changes.
  Only a verified answer ends the failures in a row, not a
  rebuild; 2 minutes without a failure end them too (an idle lane).
  Metrics
  `agent_runner_hub_*{lane}` and the alert `agent-runner-hub-unreachable` (08-monitoring.md §3, §5).
- Outbox per `03-api.md` §6.1: items written in the same local transaction as the state change they describe;
  pushed in batches (≤ 500 items / 4 MiB) whenever non-empty: at once when no push started within the last 100 ms, else 100 ms after the start of the previous push (start to start; items written while a push is on the way leave together with the next one), never two batches at once (device rate budget `03-api.md` §1 and §6.1, ADR-048);
  a push still unanswered after three times the median time to an answer of the last 16 answered pushes, at least 150 ms, is sent once more with the same body and a new signature on another connection, the first answer counts and the other request is cancelled; at most one copy per 2 s and none for a batch above 256 KiB (hedged push, ADR-050, log `push_hedged after_ms=…`).
  After a push the hub stored only in part (`acked_through` below its last item, no `reseal`), the next batch holds four times the stored items, at least 32; once the hub stored such a full batch completely, the next one holds up to 500 again (ADR-048, amendment).
  The steps `vm_assigning` and `vm_ready` of a start that waits for the hub also go at once in a request of their own (`ahead: true`), beside the push that is on the way, while the newest device state says `starts_ahead: true`.
  They keep their numbers and stay in the outbox; a start with any other transition still waiting there goes with the outbox alone.
  Without an answer they go again after 10 s (`confirm.ASK_S`), with the read of the device state that was there before.
  The steps after them, `sandbox_ready`, `agent_starting` and `prompt_delivering` or the `failed` that ends the start, go the same way while the device state says `start_steps_ahead: true` and another item waits in front of one of them (`sync/starts.py`).
  `failed` goes with the outbox alone while an item before it there reports a prompt of the task as withdrawn or refused, an instruction of the session as refused, or the refusal of its model access (`access_refused`): the hub decides on the next attempt by them.
  The first turn and what follows it go with the outbox alone, so a turn that is over never reads as work for as long as the outbox runs behind (KONZEPT E-106).
  A daemon that starts takes up the starts whose steps an earlier one left in the outbox, and those the device state still names in a state of their start.
  Outbox content is kept as plaintext encrypted with
  the storage key (the combined body of a divided `runtime` item stands in the clear beside it, as it did in
  `runner.billing_item`: IDs, capacity and times); events are sealed at the first push attempt and the sealed bytes are reused for every retry,
  re-sealed only after `status:"reseal"` (`04-crypto.md` §5.12).
  After a local store wipe the outbox continues at
  `last_origin_seq + 1` and prompts listed in `delivered_prompt_event_ids` are never delivered again (`03-api.md`
  §6.1); sessions the hub still lists for this device but the wiped store does not know (children included) are
  reported `failed` (`device_shutdown`), or `stopped` when the hub wants them stopped, so the next follow-up starts a
  new main session (DR-01, KOR-09).
  `pushed_origin_seq`
  advances only on `acked_through`.
  A push of the loop writes once: `pushed_origin_seq` is stored in the transaction that seals the next batch, at most
  one interval after the answer, and the batch is taken after the wait of the interval, not before it as well.
  An answer that needs a new item (a session's state after a refusal, below) is stored at once, `pushed_origin_seq` and the new items in one transaction.
  A runner that ends in between sends the items again (`replayed`).
  `409 origin_seq_gap` → resend from `detail.expected`; when `expected` lies below
  the stored items (they were pruned, the hub was restored from an older export) the runner confirms the hub's
  position (`GET /v1/device/state`: `active`, `last_origin_seq == expected − 1`), renumbers its stored items gaplessly
  from `expected` (sealed bytes kept, `04-crypto.md` §5.12), reports the loss (log and audit `runner.alert`
  `{alert:"outbox_items_lost",value:<count>}`) and keeps pushing; unconfirmed → retried (KOR-10).
  `409
  origin_seq_conflict` after a power cut that cost the store its newest commits (the hub holds items the store lost,
  and the store gave their numbers to new items) is repaired once per process (HOT-25).
  The hub does not name the
  disputed item and the store may still hold items the hub has (`replayed`; their `acked_through` is the hub's
  position, beyond the batch, and only the batch counts): a conflict on several items is narrowed by pushing single
  items until one meets it.
  When no push of this process stored anything yet, that item is `pushed_origin_seq + 1`,
  and `GET /v1/device/state` (`active`) puts the hub at or past it and at most 500 items ahead of
  `pushed_origin_seq`, the runner moves its
  unacknowledged items behind the hub's position (sealed bytes kept), takes it as `pushed_origin_seq`, reports the
  lost items (log and audit `runner.alert {alert:"outbox_conflict_recovered",value:<count>}`) and keeps pushing; an
  unconfirmed position is retried.
  Every other conflict is real – two devices with one identity (it comes after
  answered pushes, or again), a store restored from an old backup (far behind) – and fatal: stop the `sync` task,
  keep sessions running, log `runner.sync conflict_fatal reason=after_answer|not_contiguous|hub_behind|too_far|unproven` and
  `runner.alert origin_seq_conflict`, set the metric (`agent_runner_device_sync_fatal 1`), require operator action
  (`agent-runner doctor` explains).
  A push with a combined `runtime` item names `needs: ["ticks"]` (`03-api.md` §6.1, ADR-062 section 3).
  A hub from before `ticks` refuses it as a whole (`400 request_invalid`) and has no receipt of it.
  The runner then reads the hub's position (`GET /v1/device/state`, `active`; unconfirmed → retried).
  A combined item up to that position was charged by the hub that stored it and is only compared: it goes without `needs`, alone with a second item under `origin_seq` 2^53 − 1, so the hub refuses the push in any case and stores nothing.
  `409 origin_seq_gap` with `detail.expected` above the item counts as `replayed` with `acked_through = expected − 1`; otherwise the hub was restored and the runner resends from `expected`, with `needs`.
  `409 origin_seq_conflict` is a conflict as above.
  One above it is divided (`sync.outbox.divide`, log `runner.sync runtime_divided hub=… items=…`): the first measurement goes under its number, and the row keeps the combined body (`outbox.sealed`).
  The others follow behind the last item in the transaction that stores the hub's acknowledgement of the first (`runtime_rest origin_seq=… items=…`); no other item is renumbered.
  A conflict at a divided item, also in a later process, means that a push still under way stored the combined item behind that position.
  The item then gets its combined body back (`runtime_undivided origin_seq=…`) and the runner asks which body the hub has, as below; nothing follows once that is the combined one, so its runtime is charged once.
  A push ends at a divided item, and nothing behind it goes before its answer, because the hub deletes the receipts below its position after an hour and then compares no body.
  After `replayed` for the first measurement the hub's position in the same answer (`acked_through`) decides; one read later could be that of a hub restored in between.
  At the item, the others follow; beyond it, the hub has the combined item, which the row gets back, and nothing follows.
  After an answered push of the same process a conflict is fatal as above; before one, a combined item in conflict may be one whose division a power cut took from the store.
  Before the repair of a lost tail the runner therefore asks which body the hub has, in turn with the first measurement and with the combined item, while the store keeps the combined body (`runtime_asked origin_seq=… question=first|combined`).
  Each question is only compared as above, so none is ever stored, and a hub that was restored to before the item is resent from `expected`.
  `replayed` with the hub's position at the item was compared: the combined item is acknowledged; after the first measurement the item is divided and the others follow.
  Otherwise three answers in a row that agree decide, when at most 10 s lie between the start of each push and the answer to the next (`push.SERIES_S`; a hub that is restored is away for longer); else the runner goes on asking.
  The time is taken from a clock that goes on while the host sleeps.
  No number of slower answers decides instead, because the hub may have been restored between any two of them, and a rule of the runner's own about how many are enough would be a policy, which is the hub's (ADR-820 section 3).
  The outbox of the device then waits until the hub answers in time; its backlog raises the alert `agent-runner-outbox-backlog`, and each answer writes a line `runtime_asked`.
  The same holds while only the hub's position is missing.
  Three conflicts are a foreign item, and the conflict is handled like any other, when the hub's position comes within 10 s of the start of the last push; else the runner goes on asking (`position_late origin_seq=…`).
  The same time holds for the position after the one conflict of any other item, also in an open range: when it comes later, the item is sent again under its number, because the hub may have been restored since and may have taken the item from a push still under way.
  A conflict between two `replayed` proves that the receipt is there and the hub has the body that was `replayed`: the item counts as acknowledged and nothing follows (`runtime_taken origin_seq=… as=first|combined`).
  Three `replayed` from a hub beyond the item prove that the receipt is gone.
  When the item met a conflict, alone or as one of several, this ends in a stop whatever its age (`conflict_fatal reason=unproven`).
  The hub may have charged the item or its first measurement, or hold a foreign item there, and the age tells none of these apart, because the hub's clock may have been set forward for a while.
  So no item gets another number for a receipt that is missing, only after conflicts the hub compared.
  Nothing proves more about the other items stored by then, as far as the hub's position reaches.
  They form the open range: the log names all of them (`conflict_range from=… to=… hub=… items=<kind>:<count>,…`), and `runner.sync_state` keeps that position (`outbox_unproven`).
  The runner settles the range before it stops: its items go on alone, and an item written meanwhile gets a number behind the range.
  `sync.outbox.step_range` is the only place that decides the numbers: an item of the range keeps its own, or gets one behind the range when the hub proved that it has a foreign one there (`item_moved origin_seq=… to=…`; `outbox_aside` keeps the former numbers of all that moved, and behind the range they stand in the order of these).
  The later items of the range whose order counts and that the hub does not have yet stay behind it, because one may need it or replace what it says: the end of an operation comes after its result event and after its `executing`, and of these items the newest state of a session, an operation or a VM stays the last one.
  A later item the hub has already keeps its number, so the moved one reaches the hub after it, a state as well as the first running time of a Mac.
  Up to the hub's position the hub compares each of them first, so none it has already goes again under another number, and one that is foreign follows by itself.
  That push holds a second item no hub can take, so nothing of it is ever stored: a hub restored to right before such an item names its position instead of taking the item before the one it has to follow, and the item moves as well.
  Those behind the hub's position the hub does not have: they move at once (`item_moved … others=…`), also when it is restored to before them later (`range_again … others=…`).
  The order of the kinds the hub adds up (`runtime`, `usage` and `run_usage`, `outbox.COUNTED`) does not count, since each names all it is charged by: they keep their numbers unless they are foreign themselves.
  A `usage` item also replaces the context fill, the provider and the cost basis the hub shows for its session: after a foreign one moved these may be the older ones until the session's next item, which is accepted because every moved item risks being charged twice.
  The exception is the `runtime` of a Mac, whose first item starts a booking or its minimum time: with a foreign one move the later ones of Macs the hub does not have.
  Nothing behind the range is sent before one commit closes it, drops the position and sets the marker.
  The steps of a start that go ahead of the outbox (ADR-048) are the exception, `vm_assigning` and `vm_ready` as well as the later ones, so a start never waits for the range: they carry no running time, and the hub stores them under no number.
  The hub's position that closes the range must come within 10 s as well; a later one is asked for again (`position_late`), because the hub may have been restored since to before the end of the range.
  So a hub that is not beyond the stored position has no item under a second number, whatever commits the store lost, and once the operator cleared the marker this conflict changes no number any more.
  All states of an item while a range is open or was just closed; each row is one commit, and a runner that ends after it goes on with the row that fits what the store has:

  | Item | Sent before | Hub's answer now | Receipt | Position in the store | What follows |
  | --- | --- | --- | --- | --- | --- |
  | In conflict, first of the range | yes | three times `replayed` | gone | not yet | the position is stored, the range is open |
  | Of the range | yes or no | `replayed` | gone or not known | stored | acknowledged, named (`item_unproven`), no other number |
  | Of the range | yes or no | `replayed`, the hub's position is the item | there | stored | acknowledged |
  | Of the range | no, or lost by a restored hub | `ok` | there now | stored | charged under its number |
  | Of the range | no | conflict, for a combined item three times | there, a foreign item | stored | this item moves behind the range, and with it the later ones whose order counts and the hub does not have |
  | Of the range, an event that cannot be sealed | no | not asked | – | stored | waits in its scope's queue, no other number changes |
  | None left, the hub is at the stored position | – | – | – | stored | range closed: the stored position counts as pushed |
  | None left, the hub is before the stored position | – | – | – | stored | the numbers from there on are filled, as below |
  | Of the range, the hub has its first measurement | yes | `replayed` to that one alone | there | stored | the others follow behind the range |
  | In conflict or none left, the hub is beyond the stored position | not known, the store lost it | conflict, or – | any | stored | range closed: all up to the hub's position acknowledged and named (`conflict_range`), no other number |
  | In conflict, a stored item does not open | no | conflict | there, a foreign item | stored | stop `outbox_corrupt`, no number changes, the range stays open |
  | Of the range | lost by a restored hub | `origin_seq_gap` | none | stored | the items go again from there, free numbers are filled |
  | Any, the hub is behind the item in conflict | – | position before the item | – | stored | stop `hub_behind`, the range stays open |
  | Behind the range | no | not asked | none | stored | waits until the range is closed |
  | Any, after the stop | no | `ok` | there | dropped | charged under the number it has |
  | Any, after the stop | yes, the store lost it | `replayed` | there or gone | dropped | acknowledged under the number it has |

  A hub beyond the stored position mostly has items that were sent after the range was closed: the store lost that commit in a power cut and no longer knows the numbers.
  An item not sent before that power cut, or written only after it, may then stay uncharged, which its name in the log tells; once the hub deleted all its receipts, one written only after it is `replayed` without a name.
  A hub restored to before the stored position takes only the next number, and no item may get a number of the range that is not its own.
  So each number of the range without an item gets an audit `runner.alert` `{alert:"outbox_items_lost",value:1}`, always with the same body, so that it is `replayed` when a lost commit makes the runner write it again (`range_again from=… filled=…`, `runner.alert outbox_items_lost`).
  One commit fills at most 5,000 numbers (`outbox.REFILL_BATCH`), so a long range needs neither much memory nor a long lock; once the hub has those, the next part is filled from its position then, and each part writes its own line `range_again`.
  While a range is open, how far the hub is ahead does not matter (`too_far`).
  A runner from before the open range gives a new item a number inside it, so this behaviour raises the runner version (`runner_raises/PR-5531.json`, ADR-1299).
  Three cases stay as they are for every other repaired conflict, and the items are charged twice: after they were sent, a store loses also the commits from before the range was found, or a repair without an open range; or the hub is restored to before the range after its close, the items follow the restored position, and the store then loses that commit too.
  A fourth one is the running time of a Mac that moved because the hub was restored to before it: a push still under way under its former number that reaches the hub right when it expects that number is charged as well.
  Two more come from an event that waits for its key or its seal, when the store has no range open:
  - An event that cannot be sealed leaves its number to the items behind it (`scope_held`), and the store loses that commit after they were sent: sealed after all, the event goes under its old number, and the items behind it, which the hub has under lower ones, go under theirs.
  - The store loses only the sealed bytes of an event the hub has: sealed anew they differ; without the key the event leaves its number to the items behind it, which then go under lower ones than the hub has them.
  In both the hub's answer to each number decides what follows, for the event as well as for every item behind it:
  - The receipt is gone: the item is `replayed` and not charged again, also when the hub has another item there and never got this one.
    So an event whose wait was lost can get lost itself, and so can an item written later that gets a number the hub has given already; no line names it when the runner knows of no conflict.
  - The receipt is there, and the hub has another body: that is a conflict, and when it is repaired like a lost tail, the item and all behind it get new numbers, and the running time among them that the hub has is charged twice.
  - The hub does not have the number yet: it takes the item, which is charged twice when it is running time the hub has under another number.
  With a range open in the store, an event of the range is settled as in the table, and no running time of the range moves because the event moves or waits.
  Running time behind the range gets a lower number when an event, or an item that waits with it, leaves the numbers there.
  When the store loses that commit and the one that closed the range after the items were sent, the hub is beyond the stored position: the range is closed at the hub's position, and all that has a number up to there at that moment counts as acknowledged.
  Running time that has a number behind it then is still to be sent, under that number or a lower one it gets later, and is charged twice when the hub has it already.
  The sealed bytes and the numbers are stored before anything is sent, so all of these need a power cut that takes confirmed commits.
  The event itself is not stored twice: the hub knows it by its ID and refuses other bytes under that ID alone.
  An item that met none counts as acknowledged, whatever its age (`runtime_taken … as=unproven`).
  A conflict of its first measurement alone is none of the item: mostly the hub has the combined item of a late push, and a foreign item there, which leaves the runtime uncharged, cannot be told from it once the receipt is gone.
  After a conflict of several items the last number of that push stands in `runner.sync_state` (`outbox_narrowed`) until the conflict is settled: up to it also a later process sends single items, and asks in the same way for a combined one written less than 30 minutes ago that is answered `replayed` by a hub beyond it.
  An older one counts as acknowledged, because its receipt may have gone long before the conflict, and so does one that is not combined.
  The log names each (`item_unproven`), because the range of a stop behind it begins later.
  So does every item answered `replayed` without a conflict the runner knows of, also when the answer with a conflict was lost and the receipt went before the next push: a missing receipt alone is no proof that the hub never took the item, because the hub's clock may have been wrong for a while.
  The number of the item, and whether it met a conflict, stand in `runner.sync_state` (`outbox_asked`), so a later process asks for it as well, from the beginning.
  When the write of `outbox_asked` or `outbox_narrowed` fails, it is repeated in the transaction of the next push, before anything is sent.
  When the process ends before that push and the receipt goes too, no later process knows of the conflict, and the item stays uncharged.
  When only the confirmation of the commit that divides an item is lost, the store says whether it happened: the item goes on as a divided one, or is asked for again.
  A power cut that takes the commit which wrote the other measurements, after items behind them were pushed, leaves no proof which of them the hub has: nothing follows, so those not pushed stay uncharged and none is charged twice.
  The log names the item (`runtime_undivided`).
  When the power cut takes the commit of the division as well, it names the item (`runtime_taken … as=first`) only while the hub has its receipt; after that the item is `replayed` without a name, unless the store still has an open range, a conflict of several items or a question (`outbox_unproven`, `outbox_narrowed`, `outbox_asked`) that covers it.
  `status:"rejected"` items are logged and skipped (HOT-44: `runner.sync
  item_rejected origin_seq=… item_kind=… error=<code>`, a `session_transition` also with `from=<the hub's state>
  to=<the reported state>`; `runner.alert session_transition_rejected|outbox_item_rejected …`; counted in
  `agent_runner_device_outbox_rejected_total`, alert `agent-runner-outbox-rejected`).
  After a refused
  `session_transition` the runner reports the session's full current state from `runner.session` as a
  `session_transition` with `resync:true` (`sync.resync`; not after a refused report, not for an ended or unknown
  session), which the hub takes from every state that has not begun to end.
  Like every transition it names null for `model_id` and `agent_version` only to a hub that takes it (`transition_resets`, §6).
  A refusal that names the hub's `state` comes from its state machine, so that hub reads null and the report keeps it.
  A transition or report with such a null that was refused with `request_invalid` and without a `state` is followed by one without the null, whatever the newest device state says, because a hub that was rolled back refuses it before the device learns of it.
  The same follows one that is answered `replayed`: the answer that got lost may have been that refusal.
  A `stopped` or `failed` goes again as the same body without the null fields and without `resync`, since nothing else would report it again; a hub that had taken it is told the state it has, which changes nothing.
  The `stopping` of a session cut for a move (`cut`, ADR-631) goes again in the same way.
  For a live session the full current state goes; while the reported transition still names that state, its time, reason and wait stay as reported.
  The hub takes such a wait only while its own did not change after that time (`session.wait_at`), so a repeated report never brings back a wait the hub changed or cleared since.
  Model, access and version are always the present ones of the session and its golden image, never those of the refused transition when the session knows them.
  A model or version the session no longer has is left out for a hub that takes no null, so a reset that an older hub refused stays visible there until the session's next real change of state.
  A live state without a null whose refusal is lost and that is sent again is answered `replayed` and followed by nothing: the hub keeps its state until the session's next change of state.
  Hub and runner allow the same
  transitions (`contracts/enums/session-states.json`).
- Retention (task `retention`, KOR-03): acknowledged outbox items older than 1 h are deleted (a prefix only; the item
  with the highest `origin_seq` always stays; nothing while the hub's position is unknown); `prompt_event` rows whose
  delivery is final and unchanged for 24 h are deleted; `subscription_generation` rows end 90 days after their record (§10.6).
- Scope queues (ADR-047, KOR-08): an `event` the runner cannot seal yet (no key of the needed epoch, no verified log
  head) moves with every later item of its scope (an `operation_transition` naming a held result belongs to it) to
  `runner.outbox_held`, outside the numbering; the other later items are renumbered gaplessly and pushed at once, and
  new items of a waiting scope join its queue without an `origin_seq`.
  Before each batch the first item of every queue
  is tried again; once it seals, the queue is numbered after the current end.
  Only items the hub never stored are
  moved or renumbered.
  Reconcile step `outbox` (order 45) discards a queue only when the verified log shows the device
  may no longer read the scope, with audit `runner.alert {alert:"outbox_discarded",value:<items>}`; held items are not
  part of the outbox backlog.
- Pull: one cursor per scope (`inbox_cursor`), `GET /v1/device/pull` until empty after each `events` hint and every
  30 s.
  The pull names the kinds the runner has a consumer for and asks for the heads of its scopes: once a scope has no such
  event left, its cursor is set to the head, so the events of other kinds - nearly all of a workgroup's traffic - are
  passed in one step, never received.
  What a session waits for is fetched by its own key also above the cursor and while a pull runs, so it never waits
  behind the events of other sessions: a routed prompt together with the earlier prompts of its task, the request of a
  child placed on the device and the result an operation waits for.
  The workgroup's settings between the cursor and such an event come first; the cursor stays, and the pull passes the
  event later without handing it over again.
  A workgroup scope that has not begun yet is begun first, and a scope the device left or whose organization it stopped
  during a pull keeps its cursor.
  A runner that announces `wait.self_pull` gets the `events` hint only for the kinds a device consumes (ADR-1191,
  `agent_hub.events.notify.HINTED_KINDS`) and not for `operation.params` and `operation.result`, which whoever needs
  one fetches by its operation (`FETCHED_KINDS` there), so it asks for every pull it waits for itself: a wraps run that
  stored a key (`keys_stored`), a reconcile run whose verified logs give the device a scope its newest pull did not cover
  (`scopes_added`), a workgroup the device got during a pull, a pull that ended at its round limit while the hub still
  had more, the hub's `reconcile` hint, which it also sends after hints of the device it lost (`hints_lost`), and a
  remote subagent's wait for its settled or late request (`_settled`, `_late`) each start a pull at once.
  A pull of any caller that raised or left a scope blocked by a failing consumer or begin is tried again after 1 s,
  then after twice the wait before, at most 30 s, until a pull ends without either; a held key or a stopped org does
  not count.
  The hub leaves out the events of a scope sealed with an epoch below the first one the device
  held by the verified log (the epochs whose `epoch_holders` include it; lowered to the epochs of the keys of an
  invitation package it accepted and to the oldest epoch of a wrap stored for it): the runner could only skip them (`key_missing`), while an event it opens or waits for (`key_waiting`) is
  always returned.
  A newly assigned device therefore starts at the events of its own epochs, and its cursor moves past
  the older ones with the first page.
  A workgroup scope the device gets for the first time (no cursor) begins at its present position (ADR-538 §6a): the device loads the state kinds (`settings.workgroup`, `task.meta`, `task.agent_name`, the whiteboard kinds) up to the position the hub names with them (`heads=true`), sets its cursor there and keeps it in `inbox_start`; it loads no history.
  A begin keeps the position of each event it handled (`inbox_begin`), so one that fails or is cut off goes on behind it with the next pull; one pull reads at most 1000 pages of a begin and the next one, which starts at once, goes on, so no number of events is too many.
  What lies below the position is fetched as well only as something names it (`Inbox.fetch`, the same checks and consumers): a routed prompt by its `scope_seq`, a child's `operation.params` and an operation's `operation.result` by `ref`, a task's chat by `task` (`queries.refetch`).
  A fetch that fails never stands for "nothing there".
  The org scope holds only state and is pulled from its start; a scope with a cursor is never begun again.
  One kind comes of every epoch: `settings.skills` of the org scope (ADR-433
  §1), which the consumer `skills.settings` keeps also unopened (`Consumer.unopened`), so a skill source this device
  cannot read fails the organization's starts loudly instead of being missing.
  The hub records which scopes a pull without `kinds` drained (`device_presence.inbox_drained`).
  The runner's pull names its kinds since 2026-12-26, so only an older runner's pull is recorded.
  The scheduler does not read the record: a device that is still catching up on the workgroup is not passed over
  (ADR-819 §4, 03-api.md §4.6.2).
- WebSocket: signed upgrade; heartbeat every 15 s with capacity, sessions, VMs; reconnect backoff 1 s doubling to
  30 s, ±20 % jitter, reset after 30 s stable.
  When the read of the sessions fails, the heartbeat carries `sessions` null and never an empty list (`runner.sync heartbeat_section_failed`, ADR-371).
  Order on reconnect: reconcile → push outbox → pull.
  A hint whose handler only wakes a task of the daemon (`sync.hints.at_once`: `session.start`, `reconcile`, `log`, `wraps`, `decertified`, `events`, `session.orchestrator`, `github_events`, `notice_now`, `fix_order_now`, `request`, `work.call`) is handled as it arrives, also while the reconnect steps run.
  The others (`prompt`, `session.control`, `credentials`, `ping`, `browser`, `hello`) wait in arrival order, at most 256; beyond, they become one `reconcile` (`hints_overflow buffer=256`).
  Before (2026-12-26, intern#800) all of them waited in that one line behind handlers that ask the hub and the guests, so the line overflowed on every device and dropped the hints of new sessions.
  The features of
  the upgrade (`Agent-Features`) are computed again after every heartbeat, off the event loop; when they differ from
  what the connection announced (the login program was installed or removed, `login.cli_missing`, §11.2) the runner
  ends the connection (`runner.sync features_changed`) and the next one announces the new set.
- Hardware name (`agent_runner.hardware`, determined once per daemon on the first connect): on macOS the runner runs
  `/usr/sbin/system_profiler SPHardwareDataType` (20 s at most) and takes `Model Name` and `Chip` without the maker's
  word "Apple" ("Mac Studio M5 Ultra"; an Intel Mac by its model alone); on Linux it reads the firmware tables
  `/sys/class/dmi/id/sys_vendor` and `product_name` (maker and model, placeholders such as "To Be Filled By O.E.M."
  count as unset), else `/proc/device-tree/model`; without either, the first label of the host name (never
  `localhost`).
  The result – one line, at most 100 code points – goes with every upgrade request as the header
  `Agent-Device-Name` (percent-encoded UTF-8; left out when nothing is known), `03-api.md` §6.2.
  It is the proposal
  for the device's label; the hub sees it in plaintext like `os` and `arch` (`04-crypto.md` §7).
- Host name (`agent_runner.hardware.this_host_name`, ADR-3033, read again on every connect so a renamed computer shows its new name): the first label of the host name, without the domain, never `localhost` and never empty.
  It goes with every upgrade request as the header `Agent-Host-Name` (percent-encoded UTF-8; left out when no host name is known or it cannot be read), `03-api.md` §6.2.
  The runner decides nothing by it (E-76): it is the device's display name only, and devices stay interchangeable (E-78).
- Every hub response is verified against the pinned hub key (`agent-response-v1`); verification failure =
  transport error (retry), never acted upon.

### 2.4 Inbound verification (mandatory before acting)

Events: E1–E6 + author right at `lh` (for a `prompt` also in the verified head at receipt); device-relevant kinds only.
Log entries: L1–L10.
Wraps: W1–W3.
Credential
records: author signature, author is the owner or a device eligible for the owner's `CK`.
Device requests:
user signature (identity key from a verified log of a shared org), addressed to this device, not expired.
Anything failing verification is ignored, audited (`audit` outbox item, action `runner.inbound_rejected`, result
`rejected`, metadata only) and counted (`agent_runner_device_verify_failures_total`).
A refusal that depends only
on the device's copy of the logs (a wrap's entitlement, a request's user) is judged only after the platform log and
the acting orgs' logs were refreshed from the hub; a rightful item ahead of the copy is then accepted without audit
(HOT-04, KOR-17).

### 2.5 Catch-up wrapping

After every reconcile the runner calls `GET /v1/orgs/{org}/catch-up`-equivalent for devices (computed locally
from the verified log) and uploads wraps it may create under W2 for: new members and new devices of workgroups it
holds `WK` for, `OK` for org members/devices, and owners' `CK` for eligible devices.
Rate: ≤ 200 wraps per
reconcile.

### 2.5a Joining every organization with platform access (ADR-471)

A certified platform device that announced `log.platform_join` signs, in the reconcile step `platformjoin` (order 85,
after the catch-up), its own `device_assign_org` for every organization of `platform_join` in `GET /v1/device/state`
(at most 50 per run, each at the head the hub names) and sends it to `POST /v1/device/platform-join`.
It signs only
while its verified platform log certifies its keys, only with the `platform_seq` of that certification, and never for
an organization it already acts in; a refusal (`seq_conflict`, `peer_outdated`, `platform_access_denied`, a log code)
is logged (`runner.platform_join refused org=… code=…`) and the item skipped.
The hub's `log` hint of each join starts
the next run, which fetches and verifies the organization's log; the devices and clients that hold its keys wrap them
for this device by their catch-up (§2.5), and the scheduler places nothing of a workgroup there before its key is
there (`keys_pending`).
Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule
[E-62](../KONZEPT.md#e-62), step P7): a runner device of the platform no longer receives organization and workgroup
keys; the scheduler judges it by the sealed-session feature its release announces and by a central executor holding
the workgroup's current key instead, and the guest's boot key is a precondition for delivering a session, not for
placing it.

### 2.5b Platform key **(new, ADR-470)**

Reconcile step 35 (`platformkey.reconcile`), on a certified platform device only: `GET /v1/device/platform-key` (page by
page), the certificates verified under `AGENT_RUNNER_PLATFORM_ROOT_KEY`; the device's own wraps of the platform key
are taken from the root or a platform device the verified platform log certifies now, with key confirmation against
the certificate, and stored as scope `platform` (nil scope ID, source `platform`); every user's `CK` sealed for an
epoch it holds is taken only from a platform device the verified platform log certifies now and stored as scope `cred` with source
`platform`, its wrapper and the wrapper's certification (`wrapped_by`, `wrapper_seq`); first, every such `CK` whose
wrapper certification the verified log no longer holds valid (also after a new certification of the same device) is
dropped (`runner.platform_key dropped user=… epoch=… code=wrapper_decertified`) and never sealed again.
Then the newest usable epoch (04-crypto.md §4.15) is wrapped for the platform devices the hub lists as
missing (keys from the verified platform log) and every user `CK` the device holds from its own source (a wrap or a
package, never one taken through the platform key) is sealed for it
(`POST /v1/device/platform-key/wraps`, at most 200 per run, each slot once per daemon; refused wraps are isolated by
halving and wait for the next platform-log head).
A record a platform device authored verifies with its key from the
verified platform log (§2.6).
A device of an organization never runs the step.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §5 (rule [E-62](../KONZEPT.md#e-62)): from step P5 a
> runner device seals no `CK` for the platform key any more (the desired state says so); `CK` go to the central
> platform key (04-crypto.md §4.15), which only central executors hold.
> From the strip (P6) this step no longer runs on
> a runner device: it holds no platform key, and the hub refuses its credential reads.
> This section describes the
> state built today.

### 2.6 Credential cache

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §6 (rule [E-62](../KONZEPT.md#e-62), step P6): a runner
> device of the platform has no credential cache; the records are fetched and opened by the central executor.
> This
> section describes the state built today.

Records are fetched on `credentials` hint or when a session needs them, cached encrypted (`credential_cache`),
decrypted only for the duration of use (gateway provisioning, GitHub call, quota poll).
Deleted credentials
(`404`) are purged from cache and from all guest gateways (`PUT …/credential` with access removed → session
gets `model_access_unavailable` on the next request and is stopped with that reason), unless the session is a running
main session that another access allowed now takes over: then it is moved there (§10.7 running sessions, ADR-081 §4
point 9), or a subagent whose refused turn is still continued: then it waits without an access (§10.7 "A removed own record", ADR-4686).

## 3. VM management (ADR-009)

### 3.1 Golden image

- Defined in `images/golden.yaml` (Lima template) + `images/provision/*.sh` + `images/files/`:
  `minimumLimaVersion 2.3.0`, `vmType: vz`, `arch: aarch64`, image Ubuntu 24.04 arm64 cloud image with pinned
  URL **and** `digest: sha256:…`, `cpus/memory/disk` from config, `mounts: []`, `containerd {system:false,
  user:false}`, no port forwards except
  `portForwards: [{guestSocket: "/run/agent-guest/control.sock", hostSocket: "{{.Dir}}/sock/agent-guest.sock"}]`.
- Provisioning (system mode, idempotent, guarded by `/var/lib/agent-golden.done`): slim steps of Spike A
  (`slim.yaml`: purge snapd and listed packages, disable timers, mask `systemd-networkd-wait-online`, GRUB timeout
  0; no automatic package update (HOT-60): `apt-daily`, `apt-daily-upgrade` and `unattended-upgrades` masked,
  `APT::Periodic` set to 0, `unattended-upgrades` and `needrestart` purged); install `tmux`, `nftables`, `acl`; Node LTS from a pinned tarball (sha256 verified); Claude Code
  **2.1.355** from a pinned npm tarball (`npm install -g <file>` after sha256 check) installed to
  `/opt/claude/claude` (real binary path recorded), auto-updater disabled (managed settings env + `DISABLE_AUTOUPDATER`);
  copy `agent_guest` to `/opt/agent-guest/` (root, 0755, files 0644); `/etc/claude-code/managed-settings.json`
  (§4.2); `/opt/agent-guest/mcp.json`; harness static text `/opt/agent-guest/harness/RULES.md`; nftables
  `/etc/nftables.d/agent-sessions.nft` (§4.3); users and groups (§5.1); `/srv/sessions` own bind mount
  `noexec,nosuid,nodev` (fstab); systemd units `agent-guest-control.service` and `agent-guest-api.service`
  (enabled); a boot-time unit `agent-guest-harden.service` (runs **every boot**, after cloud-init, because Lima
  re-runs cloud-init on every clone and writes the default user's sudo rule) replaces that rule by the image's own
  (`/etc/sudoers.d/90-agent-guest` for the Lima default user - the runner account on the host, the only member of
  `agent-ctl`) and consumes the control token (below).
  The rule is a property of the device, not of the golden
  (ADR-465 section 6 and its addendum): the runner hands every start the Lima parameter `AGENT_GUEST_OPERATOR_ROOT`
  from the hub's decision `guest_operator_root` (§1.3, ADR-820; true by default only for platform devices, then `on`); for exactly `on` the unit
  writes `sudoers-operator-root.in` (root), for anything else - `off`, an unknown value, no parameter - `sudoers.in`
  (only `systemctl restart` of `agent-guest-control` and `agent-guest-api`, plus Lima's two reads `cat
  /mnt/lima-cidata/param.env` and `tail -n 20 /var/log/cloud-init-output.log`, HOT-34, and
  `/usr/local/sbin/agent-guest-attach.sh`, the person's terminal on a session's pane of ADR-544, §11.3b).
  Fail closed: on a boot that is
  not `on` a full grant of an earlier boot is removed before anything can fail.
  Session users have no sudo rule in
  either case; nftables, the peer/UID checks, the turn check and TEST_MODE (its own grant, ADR-036) are unchanged.
- Build: `agent-runner image build` → `limactl create --name=golden-build-<hex>` + `start` → provisioning →
  `exec_libs` computation (`ldd` of `/opt/claude/claude` and of the Python interpreter + `_ctypes`; realpaths,
  sorted, unique) stored in `/opt/agent-guest/exec-paths.json` → Landlock ABI probe stored in
  `/opt/agent-guest/build.json` (`{claude_version, guest_version, landlock_abi, exec_paths_sha256, built_at}`) →
  smoke tests inside (guest services healthy, `claude --version`, no automatic package updates (step `updates`,
  `images/no-auto-updates-check.sh`, HOT-60), sandbox self-test §4.5, Claude TUI start time under Landlock measured
  and stored in `build.json`) → `limactl stop` →
  `limactl rename` to `golden-<claude>-<guest>-<yyyymmdd>` → `golden` row `ready`.
  Build time target < 2 min.
  The build fails (`golden` row stays `building` then removed) if any check fails or Landlock ABI < 4.
- Exactly one golden is `ready` for new clones (newest); the build makes the one before `retired`.
  The daemon deletes
  every `retired` golden that no VM (not `deleted`) references, once two passes in
  a row found it so (task `vm-pool`, at most every 10 min, `vm.golden_cleanup`): its own instance first, then its row and
  build record; a shared cache only loses its row.
  The one before is not kept (rule E-96, amendment of 2026-12-26): nothing makes a retired golden `ready` again.
  Nothing is deleted while a release runs (the store's build lock is taken or a row
  is `building`; the lock is only probed).
  `image retire` deletes one at once (HOT-38).

### 3.2 Warm pool and assignment

- Pool VMs: running clones of the ready golden without workgroup data or credentials.
  Lima name `arp-<8 hex>`,
  `vm_id` `vm-<8 hex>` (independent random values; mapping in `runner.vm`).
  Clone: `limactl clone -y <golden>
  <name>` (APFS clone, ~0.04 s) → `limactl start -y --set '.param.AGENT_GUEST_CONTROL_TOKEN="<token>"' <name>` (token 32 random bytes b64u passed as a
  Lima param before boot; `agent-guest-harden.service` writes it to `/etc/agent-guest/control-token` (root 0600) at
  boot; only the hash stored in `runner.vm.control_token_hash`, the token itself kept in memory and in
  `$AGENT_RUNNER_HOME/vm/<vm_id>.token` 0600; the param is removed from the instance config after first use; the same
  start and every restart of the VM also set `.param.AGENT_GUEST_OPERATOR_ROOT="on|off"` (§3.1) when the instance's
  `lima.yaml` declares that parameter - Lima refuses to start an instance with a parameter its template does not use,
  so a VM of an older golden starts as before; the value is no secret and stays in `lima.yaml`; a pool VM whose
  `lima.yaml` holds another value than the device's setting now - or a value that cannot be read - is never
  assigned (the hot path deletes it and goes on) and is deleted at the next refill like one of another size, so a
  device switched off never hands out a warm VM that booted with the operator's root; a start whose `lima.yaml`
  cannot be read (`vm_config_unreadable`) or whose instance lookup fails fails instead of going ahead without the
  parameter, while an instance that no longer exists is still reported by the start itself (HOT-38))
  → sandbox self-test §4.5 (pool fill only) → `GET /v1/health` until `state:"unassigned"` (poll 100 ms,
  timeout 30 s).
- Assignment (hot path): pick a pool VM → `POST /v1/assign {vm_id, org_id, wg_id}` → `runner.vm` row
  `assigning` → `running`; outbox `vm_state`.
  Measured target 0.1 s (Spike A: 0.09–0.13 s).
- Pool size: exactly **1** ready pool VM on every device - platform devices and own devices, existing and new ones.
  The size is fixed in the code (`agent_runner.config.POOL_SIZE`), not a setting (§1.3; ADR-009 addendum of
  2026-11-26).
- Switch ([ADR-1824](../adr/1824-vms-only-on-demand-the-warm-reserve-behind-a-switch.md)): the pool keeps its VM only while the hub's device state names `warm_pool` true (the switch `warm_vm_pool` of `src/agent_hub/features.json`).
  False, and a device state without the field, means no warm VM: no refill, no hand-out, the ready pool VM is deleted at the next refill, and a session's VM is cloned on demand.
  Before the first device state after a start the pool is held: nothing is cloned and nothing deleted.
  Log line `runner.vm.warm_pool state=on|off|unknown`, once per change.
  A value that is no boolean is kept off and logged visibly as `state=unreadable cause=decision_missing` (ADR-820 §5).
- Refill: asynchronous after every assignment and every 60 s, back up to 1 pool VM, only while capacity allows (§3.4).
  A refill clone never delays a hot-path request.
  The pool follows `decisions.vm_size.cpus` (§3.3.2): a pool VM of another size is never assigned and is deleted at the next refill (it is free by definition), then replaced at the pool's size.
  A placement takes a pool VM only when its `vm_cpus` are the pool's; another size is cloned fresh.
- Fallback when the pool is empty: clone + start on the hot path (Spike A: 4.3–6.0 s incl. load with 100 VMs).
  Restart of a stopped workgroup VM: `limactl start` (Spike A: 4.1–5.9 s).
  Cold boot from the cloud image is
  never in the hot path.

### 3.3 VM states and failure handling

`pool` → `assigning` → `running` → (`stopping` → `stopped` → `running` via restart) → `deleted`.
- While the daemon stops, no clone is started or retried; clone, start and delete of one instance run under a
  per-instance lock (KOR-03).
- Clone or start failure: delete the half-created instance (`limactl delete -f`), retry once with a new name;
  second failure → the requesting session fails with reason `vm_start_failed`; metrics `agent_runner_vm_start_failures_total`.
- Guest unhealthy (health probe fails 3 times, 5 s apart) on a running VM: its sessions are handled by the session area (`vm_unreachable`), then the VM is restarted once; repeated failure → VM `stopped` and reported.
  A suspended session and one being resumed are left alone; every other session of the VM that has not ended fails `guest_unreachable`.
  An idle one fails too: its agent ends with the VM, and suspended it could leave a turn unanswered whose prompt is reported accepted only afterwards.
  The VM runs again with its own disk: a session its guest had suspended resumes there at its next prompt or instruction.
  When the VM stays `stopped` (a second failure, or a restart that fails or finds no room), its sessions are handled once more after the stop, by the same rule: one resumed in between fails too.
  Until then the reconcile suspends no session of that VM (`device_restart`); a restart of the daemon in between ends this, and the reconcile suspends them as after every device restart.
  A VM left `stopped` is started again by that prompt or instruction.
  For one that is set aside (next item) that prompt continues a main session on another VM from its newest checkpoint, and a suspended child fails `vm_start_failed` at its next instruction.
- Restart of a stopped workgroup VM fails (`limactl start` twice, e.g. `lima_timeout` both times, or a guest that
  never becomes healthy for its workgroup; HOT-34): the VM is **set aside** (`runner.vm_broken`).
  It stays `stopped`
  with its instance and disk for the analysis and is never chosen again (no preference, no restart, no golden switch
  that would delete it).
  The request that hit the failure goes on with the next step of the order below, so the
  session starts on another VM of the workgroup or on a new one (pool, else clone; logged and counted as a placement
  `new_vm`, §3.3.1).
  Paused sessions of the
  VM move with their next prompt and continue from their checkpoints (§6.3, ADR-072).
  A failed replacement ends the
  session `vm_set_aside`; no room or no ready golden stays `capacity_exhausted`.
  Alert: log line
  `runner.alert vm_broken vm_id=… code=… sessions=…` once per VM, gauge `agent_runner_device_vms_broken`, Grafana
  rule `agent-runner-vm-broken` (08-monitoring.md).
  After the analysis the operator deletes the instance
  (`limactl delete`); the reconciliation then marks the VM `deleted`.
- A workgroup may have several VMs on a device (ADR-075); a VM belongs to exactly one workgroup for its life.
  The
  VM of a session is chosen under the in-process lock of its workgroup, and the session row names its VM before the
  lock is released, so two starts never both take the last place of a VM.
  The lock covers the short decision only (ADR-2928): a clone, a restart, a replacement, a stop and a deletion run without it, and a claim holds their VM (`vm/claims.py`), so nobody else starts, stops or books it.
  So the starts of one workgroup clone side by side and do not wait for each other.
  A start that finds no running VM with room while another one of its workgroup makes a VM it could use waits for that one, 30 s in all (`JOIN_WAIT_S`), then it makes its own.
  A session tied to a VM somebody is starting or stopping (a resume on its own VM) waits until that ended.
  A start the hub places again waits at most 30 s for its turn to choose and 30 s for the turn to give room back (`LOCK_WAIT_S`); then it is refused `capacity_exhausted` (`workgroup_busy` or `memory`, `runner.vm.slot_refused`), and the hub gives it to another device.
  What a start waits for is logged when the wait begins (`runner.vm.start_waits wg_id= for= vm_id= session_id=`), and how long on the placement line below.
  **No host check** (ADR-819 §8, rule E-71):
  the hub alone decides which device takes a session, by the load score it computes from the CPU use and the RAM use
  the runner measures and reports (§3.4).
  The runner does not rank devices, compares itself with no bound to send a
  session away and does not guess the hub's next attempt: the former host check of new main sessions (the CPU bound
  and "less than a tenth of the RAM really free", with the refusal reasons of its own and the last-resort admission
  tied to the hub's `resume_from`) is removed.
  A session the hub placed is refused only for what is physically
  impossible - the reasons `memory`, `turn`, `disk` and `macos` of §3.8, a VM that cannot be cloned or booted - with
  `capacity_exhausted` (`runner.vm.slot_refused`), and the hub then leaves the device out for one heartbeat interval
  (`03-api.md` §4.6.2).
  The size of a new VM is the placement's: the hub sends `vm_cpus` (the workgroup's `session_vm_cpus`, 1-12, required) with every session, and a new VM has N = `vm_cpus` cores and `2048 * N` MiB RAM (`agent_runner.vm_size`); "the current size" below is that size, and a VM of another size keeps its sessions (a shared VM is never resized).
  Order (deterministic): (1) the VM the hub names
  (`vm_id_pref`: an operator's choice, else the running VM the hub named with the placement, ADR-3028) when it is a live VM of the workgroup; (2) for a subagent the VM of its parent,
  for a main session with `resume_from` the VM of that session, for a resume the session's own VM – regardless of
  their size; a running one gets the room check of (3) and is taken when it has room; without room the session leaves
  it for the next step when nothing live ties it there, else it stays (§3.3.1 "Preferred VMs", HOT-48).
  A new
  subagent follows the rules of a new task (ADR-075 addendum 9): its parent's VM of an older size or of an older golden
  is passed over before any room is measured (`size`, `golden`; a stopped one is left to step 4), like a full one; (3) for
  a new task a running VM of the workgroup of the current size whose room was measured **before** the placement and
  that still takes one more task as large as its largest one, subagents included (§3.3.1) - no fixed number of
  sessions per VM (ADR-075 addendum 2, HOT-32) -, in the hub's order (§3.3.3), else smallest VM ID first.
  A VM that holds a session of another agent program than the new one is passed over in every step, running or stopped, preferred or not, and nobody waits for one on its way (`program`, ADR-3028).
  The one exception is a session that resumes on its own VM.
  The program of a session on a VM is the one the device recorded (`runner.session.agent_program`), before that the one its placement named (`VmEnv.programs`), after a restart of the runner the hub's entry (`agent_program` of the device state), else Claude Code.
  A VM keeps the size it started with (it does
  not grow, ADR-075 addendum 3), so its fixed RAM and CPUs and its tasks' measured use decide how many tasks it takes.
  A running VM of an older golden than the newest ready one takes no new task either: its guest validates against
  older contracts (an operation type added later, e.g. `github.bundle`, is `unknown_type` there), and a VM that keeps
  taking tasks never drains to move to the newest golden (§3.6); it keeps its sessions and the preferences (2) of
  resumes and main sessions - not of a new subagent, which passes it over like a new task (ADR-075 addendum 9).
  No VM with room: the order goes on - a stopped VM, then a further VM of the workgroup in the free room of the
  device (§3.4, §3.8); only when that ends `capacity_exhausted` does a running VM of an older golden with room take
  the task (for a new subagent its parent's VM first, where it stays with `stay=capacity_exhausted`), else
  `capacity_exhausted` and the hub places the next attempt, ADR-013, ADR-049;
  (4) a stopped VM of the workgroup of the current size (restart; replaced by a VM of the newest golden instead when
  it may move, §3.6 – the new VM first, then the old one is deleted; one of an older golden whose sessions may not
  move is not restarted for a new task but left for them, passed over as `golden`), in store order; then a stopped
  VM of an older size whose sessions may move by the rule of §3.6: a new VM of the current size replaces it
  (`vm.size_replaced`);
  one whose sessions may not move is left for them (their preference restarts it); (5) a new VM of the current size
  from the pool, else a clone, when there is room for it (§3.4) – without a ready golden yet (a device just added still
  builds it) `capacity_exhausted` (`golden`), not `vm_start_failed` (KOR-67); (6) else the session fails
  `capacity_exhausted`.
  A VM closed for new sessions by an operator (`agent-runner vm cordon`, or a requested
  `vm replace` that waits) takes no new session in any of these steps (§3.3.1 "Closed VMs").
- Every placement is logged and counted (HOT-32): `runner.vm.placement wg_id= vm_id= reason= cpus= memory_mib=
  fits= available_mib= need_mib= load_pct= after_pct= passed_over= [from= via=] [stay=] [cordoned=] [session_id=]
  [code=] [wg_wait_ms=] [joined_ms=] [vm_ms=]` - from `WG_WAIT_NOTED_S` (1 s) on what the start waited for:
  `wg_wait_ms` the workgroup's lock, `joined_ms` VMs others of the workgroup were making or restarting, `vm_ms` its own
  clone or restart -, the chosen
  VM, its size, the room measured there (with `disk_free_mib=` and, below the minimum, `disk=low`), the VMs passed over
  with their result (`<vm_id>:full|disk|unmeasured|size|golden|cordoned|busy|program`, a preferred VM left without room or closed
  included), `cordoned=` when the chosen VM is closed for new sessions (a session tied to it, or a resume's last
  resort) or a resume refused with `vm_full` waits for a closed VM, and the reason `preferred`, `room`
  (room measured on a running VM), `restart`, `replaced`, `new_vm` (pool or clone; the start's `start_step path=`
  names which), `moved` (HOT-48: the session left the full or closed preferred VM `from=`; `via=` names the step that found the
  new one: `preferred`, `room`, `restart`, `replaced`, `new_vm`) or `refused`; each measurement also as
  `runner.vm.session_room vm_id= fits=yes|no|unknown …`.
  No session is placed on a VM without room (ADR-364
  addendum 1): a resume tied to such a VM is refused with `code=vm_full` and names why (`stay=`, §3.3.1), and the
  runner writes the alert line `runner.alert vm_full_wait vm_id= wg_id= stay= [session_id=] fits= …`.
  Metrics
  `agent_runner_vm_placements_total{reason}` and `agent_runner_vm_room_checks_total{result}` (`room`, `full`, `disk`,
  `unmeasured`, `size`, `golden`, `cordoned`, `program`; 08-monitoring.md §3).

#### 3.3.1 Room of a running VM (HOT-32)

Before a **new task** (a main session without a preferred VM) is placed on a running VM, the runner measures that VM
through its guest (`GET /v1/metrics`, the answer the monitoring samples, 08-monitoring.md §2; at most 2 s, `vm.room`).
The unit is the **task** - its main session and its subagents on that VM, grouped by `runner.session.task_id` -,
because new subagents start on the VM of their parent while it has room.
The new task fits while one more task as
large as the largest task on the VM
now still fits - **both** hold:

- Resource: RAM
  - Rule: `MemAvailable` of the VM − what the largest task uses ≥ the **reserve**: the larger of 25 % of the VM's RAM and 2 GiB (`RESERVE_FRACTION`, `RESERVE_MIB`; ADR-364 addendum 1)
  - Threshold and why: What a task needs is measured, no fixed number: the sum of `memory.current` of the sessions of the largest task that have not ended (DFX workgroup VM 2026-11-26: 350-510 MB per session).
    The reserve stays for the tasks already there to grow (subagents, a build) and for the guest itself.
    Owner, 2026-12-01: "vm dürfen nicht am anschlag laufen sondern müssen immer reserve frei haben".
    Measured that day: the VM that ran into memory pressure (`some avg60` 0.13 %) at 1.0 of 7.7 GiB available had taken its last six sessions at 1.8-2.9 GiB available with a largest task of 1 GiB, leaving 0.9-2.0 GiB - the former 10 % (0.8 GiB) let all of them in; 2 GiB refuses all of them.
- Resource: Pressure
  - Rule: PSI of the VM (`/proc/pressure/memory`): `some avg60` ≤ 0.1 % and `full avg60` = 0; swap in use ≤ 256 MiB (`SWAP_USED_MIB`)
  - Threshold and why: A VM whose tasks already wait for memory takes no new one, whatever the numbers say (a VM with room shows 0.00).
    Swap (zram) is a net, not room: background reclaim moves cold pages there without stalls and `MemAvailable` rises, so a VM using more than a little of it takes no new task either.
    Those pages stay until their process ends, so swap bars new tasks only - not a resume of a task on the VM and not the monitoring state.
    A guest without PSI or swap values (older golden) is judged by RAM alone.
- Resource: CPU
  - Rule: (1-minute load of the VM + the largest task's share) / its **own** vCPUs (`runner.vm.cpus`) ≤ `VM_LOAD_MAX_PERCENT` (default 85 %)
  - Threshold and why: The guest reports no CPU rate per session, so the load is shared evenly over the open sessions and the largest task's share is that per-session load times its sessions.
    At a load per vCPU of 1.0 processes wait for a CPU and every tool call gets slower; 85 % after one more such task keeps about one vCPU in seven free for bursts (a build, a test run).
    The finding of 2026-11-27 - 11 sessions, load 4.3 on 4 vCPUs = 108 % already before, tool calls timing out - is full by this rule; the 1-minute load smooths single spikes.
- Resource: Disk (ADR-539)
  - Rule: free space of the guest's root file system (`disk_total_bytes` − `disk_used_bytes` of the same answer, which every guest reports) ≥ `VM_DISK_FREE_MIN_MIB` (default 5120; the free blocks include the 5 % ext4 keeps for root)
  - Threshold and why: On 2026-12-03 a VM whose disk was 100 % full kept getting new sessions and resumes - RAM and load had room - and each failed `sandbox_failed` at once:
    102 failures on one VM in a few hours, 14 on another, until an operator closed both (`vm cordon`). 5 GiB measured leave the sessions about 4 GiB for the workspaces the sessions there and a new task write and for the scratch file of a context export.
    Below it the VM is passed over as `disk` (not `full`), whatever its RAM and load, and as a preferred VM it is left by every new session, as every VM without room is (ADR-364 addendum 1).
    What exists on that VM alone waits for it as on a full VM - a resumed subagent (`stay=subagent_resume`) and a resume without a complete checkpoint (`stay=task_active` when another session of its task works there, else `stay=checkpoint_due` …) - refused with `vm_full` and the alert `vm_full_wait` (ADR-364 addendum 1;
    `Room.takes_resume` is False below the minimum): moving would lose its work, and its sandbox could not start there.
    The guest frees space itself (§6.3), and the room is measured anew before every placement, so the VM takes sessions again once it is above the minimum - no operator step.
    The disk of a stopped VM is not measured: a restart for a session (step 3, a preferred stopped VM) checks no disk - RAM and load are fresh after a restart, the disk is not (ADR-539 §4 names this limit).

**The hub judges by the same formula** ([ADR-3028](../adr/3028-a-new-session-joins-a-running-session-vm-of-its-program.md), `agent_hub.scheduler.sessionroom`): it names a running VM for a session by the RAM, pressure and load rules above and the pending sessions below, from the newest samples.
The swap and the disk of the guest are not in its samples; only the runner judges them, when the session arrives.

**Sessions placed but not started yet.**
The placement names the VM of a session (`records.assign_session`) under
the workgroup lock, long before the guest starts it and reports it in `GET /v1/metrics`.
Each session of the VM that
has not ended and that its guest does not report yet holds one more largest task off the measurement - at least
512 MiB (`PENDING_MIB`, the largest session of 2026-11-26) and a load of 0.5 (`PENDING_LOAD`, a starting agent) -, so
a burst of new tasks of one workgroup does not land in one VM before any of them can be measured (`pending=` in
`runner.vm.session_room`).
An empty 4 vCPU VM takes at most seven starting tasks this way; once the guest reports them,
their measured use counts instead.
A session the guest reports while it still starts (up to `prompt_delivering`, or
`resuming`) below 512 MiB has not loaded its agent yet and holds its room the same way, and so does every resume
placed on the VM that its guest does not run yet (`VmEnv.held`: a resume keeps its row's VM until the guest took it;
the hold ends when the guest reports it starting or working, at most after 300 s, `HOLD_S`, and a hold of the same
session's earlier attempt never counts against it) - ADR-364 addendum 1: no burst of starts or resumes takes a VM below
its reserve before any of them can be measured.

**Reserve for subagents, and why this way.**
A subagent is never refused because the VM of its task is full
(`subagents.limits`, §13): it belongs to running work; refusing it would take a running task its subagents.
A **new**
subagent has its own empty workspace and nothing on its parent's VM, so when that VM has no room it starts on another
VM of the workgroup like a main session (ADR-075 addendum 9, "Preferred VMs" below; ADR-364 addendum 1: a VM below
its reserve is filled no further, also not by subagents); a stalled start of it is set up again on another VM like a main session's (slow starts below).
A
**resumed** subagent has its conversation only on its VM and no checkpoint; it waits there for room
(`code=vm_full stay=subagent_resume`, the instruction is retryable).
The room is kept where nothing runs yet - at the
placement of a new task.
Requiring room for one more task *as large as the largest one there* (subagents included)
leaves every task already on the VM about the room of a whole task for further subagents, and gives the new task room
of the same size; it is measured, so it grows with tasks that use many subagents and needs nothing extra on a VM of
single sessions.
Not chosen: a fixed number of reserved subagents per task (a number, and wrong for most tasks), a
separate lower threshold for new tasks (a second number without a measured reason), and refusing subagents above a
hard bound (refuses running work).
A task whose new subagents outgrow its VM gets them on another VM
(`reason=moved`); a resumed one that finds its VM full is logged (`reason=refused code=vm_full stay=subagent_resume`),
alerted (`runner.alert vm_full_wait`) and counted (`agent_runner_vm_placements_total`).

**Preferred VMs** (`vm_id_pref`, an operator's choice or the VM the hub named, the parent's VM of a subagent, the VM of the `resume_from`
session, the own VM of a resumed session) get the same room check as a new task (HOT-48, ADR-075 addendum 6).
Owner,
2026-12-01: "warum sollte das system eine aufgabe in einem überlasteten vm starten? wenn das system nicht von alleine
automatisch den neuen freien vm nimmt, dann ist das ein bug".
With room, the session takes the VM.
Without room
(full or not measured) no session starts or resumes there (ADR-364 addendum 1; owner, 2026-12-02: a start in a VM
without reserve must not happen any more).
It leaves the VM for the next preferred VM, a running VM with room, a
stopped VM or a new VM, in the order of §3.3, or - when it is tied to the VM - waits for room:

- Session: main session, new (a new task, `vm_id_pref`, `resume_from`)
  - Without room on a preferred VM: leaves, also when sessions of its task work there
  - Why: Its sandbox is new on any VM; its context comes from the checkpoint of the session it continues (`contexts.restore`, §6.1), which waits for that session's final checkpoint the same way on any VM of the device.
- Session: subagent, new (its parent's VM)
  - Without room on a preferred VM: leaves (ADR-364 addendum 1), also while its parent works there; and before any room is measured when the VM is of an older size or golden (ADR-075 addendum 9)
  - Why: Owner, 2026-12-02: that a subagent always lands in its parent's VM regardless of the placement checks is a bug.
    It follows the rules of a new task.
    Its workspace is new and empty on any VM; it reaches its parent only through the runner (instructions, results, pings).
    Formerly `stay=subagent`, which filled the VM of 2026-12-01 beyond its room.
- Session: main session, resumed on its own VM (§6.3) with a complete newest checkpoint (the rule of the golden switch, §3.6: `Retire.checkpoints`)
  - Without room on a preferred VM: resumes there with room for itself, else leaves - also when sessions of its task work there
  - Why: It continues from that checkpoint on the new VM, the path a session takes after its VM was set aside (§3.3, HOT-34); sessions of its task reach it through the runner.
    While its own VM has room for it (below) it stays: no move and restore for nothing.
- Session: main session, resumed on its own VM without a complete checkpoint (`stay=task_active` when another session of its task works there, else `stay=checkpoint_due` …)
  - Without room on a preferred VM: resumes there with room for itself, else waits (`code=vm_full`)
  - Why: Moving would lose work.
    Its task is on the VM already and counted in what is used, so it needs room for itself only: 512 MiB (`PENDING_MIB`) above the reserve and no memory pressure (`Room.takes_resume`; not room for a second task as large as the largest one, which would count its own task twice).
    Without that, starting it there would take the VM below its reserve: the resume places the session before any transition and answers `retry` (`resume_deferred reason=vm_full`, not counted as an attempt) - the session stays `suspended` (not working on the VM), the prompt stays queued, and the hub's watchdog of undelivered prompts bounds the wait as for any prompt that is not delivered.
- Session: subagent, resumed on its own VM (`stay=subagent_resume`)
  - Without room on a preferred VM: resumes there with room for itself, else waits (`code=vm_full`)
  - Why: Its conversation exists only on its VM and a child has no checkpoint (§6.6); a resumed child never moves.
    Same rule as the row above; it stays `suspended` and the instruction fails retryable until there is room.

"Works" means any state but `suspended`, `stopped` and `failed`.
A new session whose move finds no VM (no ready golden,
the clone failed) is refused with that code (`capacity_exhausted` …; the hub places the next attempt of a main session,
a subagent's parent learns the failed start); a resume that left its own VM and found no room anywhere
(`capacity_exhausted`) waits (`vm_full` with that code as `stay=`), a real failure (a clone, a VM set aside) fails it
as before.
Every wait of these is logged (`reason=refused code=vm_full stay=`) and alerted (`runner.alert vm_full_wait`);
a move is logged as `reason=moved from= via=`.
A resume whose own VM is stopped and finds no room to start again ends `capacity_exhausted`, and the session fails with it; the hub then goes on elsewhere for a pending prompt, a monitor, a fix order or a conflict notice.
Every other resume fails the session as well, such as one for a person's terminal, a Telegram message, a merge obligation, a working mode or the end of a model pause.
Only the wake for a finished subagent, operation or open step (§9) and the continuation of a turn that failed or was paused for credit wait instead: the session stays `suspended` without any transition (`resume_deferred reason=capacity_exhausted`, not counted as an attempt, no alert), and a later run tries again.
A ping wakes the session only while it is younger than 3600 s; after that the session sees it with its next prompt.
The two continuations wait without a time limit.
A prompt that arrives ends the wait: its own resume fails, and the hub places it elsewhere.
New tasks and new subagents avoid a full VM by the rule above; a
new subagent passes its parent's VM of an older golden or size over before its room is measured
(`passed_over=<vm>:golden|size`) and takes it back only as the fallback of `capacity_exhausted` when it has room.
A
placement that ends with a VM ends the task's hold in the device's VM start queue (§3.8, VM-QUEUE), as no next
attempt of the hub follows.
Sessions of a test
workgroup on their task's own VM (ADR-112) are the one exception: that VM gets no room check yet.

**Closed VMs** (ADR-075 addendum 10).
An operator closes one workgroup VM for new sessions with `agent-runner vm cordon
VM_ID` (§1.2; `runner.vm_cordon`) and opens it again with `vm uncordon`; a requested `vm replace` closes its VM the same
way from the request until it is carried out or ends, so new placements cannot keep it busy while the replacement
waits for its sessions.
A closed VM takes no new session in any step of §3.3: a new task passes over a running one
even with room and does not restart or replace a stopped one (`passed_over=<vm>:cordoned`, counted as
`agent_runner_vm_room_checks_total{result="cordoned"}`); a running VM of an older golden that is closed is no fallback
for `capacity_exhausted` either.
A session that prefers a closed VM is treated like one whose preferred VM has no
room, by the same rule (`VmManager._stays`) - nothing else ties it there:

- Session: main session, new (`vm_id_pref`, `resume_from`)
  - Leaves a closed preferred VM: yes, also while another session of its task works there
  - Why: as for a full VM above: a new session has nothing on the VM (ADR-364 addendum 1)
- Session: main session, resumed, whose own VM is closed
  - Leaves a closed preferred VM: yes, with a complete checkpoint; else it stays (`stay=checkpoint_due`, `stay=task_active` …) with room for itself or for a new task, otherwise it waits (`code=vm_full`)
  - Why: it continues from that checkpoint on the new VM; without one moving would lose work
- Session: subagent, new (its parent's VM)
  - Leaves a closed preferred VM: yes, also while its parent works there (ADR-075 addendum 9); the closed check comes first, so a closed parent VM of an older golden is never its `capacity_exhausted` fallback
  - Why: it follows the rules of a new task
- Session: subagent, resumed (its own VM)
  - Leaves a closed preferred VM: no (`stay=subagent_resume`), with room for itself, otherwise it waits (`code=vm_full`)
  - Why: its conversation and workspace are only on its VM (ADR-072)

A resume that left its own closed VM with a complete checkpoint but whose move finds no VM (`capacity_exhausted` and
the like) takes it back as the last resort with room for itself or for a new task, a stopped one is restarted for it
(`stay=<code>`); without that room it waits (`code=vm_full`, detail the code).
A new session is refused with the code
instead, also by a closed VM with room, and a closed stopped VM is not restarted for it (ADR-364 addendum 1).
Every
placement on a closed VM names it (`cordoned=cordon|replace|cordon,replace`), also a resume refused with `vm_full`
there; only a `vm_full` refusal writes `runner.alert vm_full_wait`.
The sessions that live on the VM are not touched - nothing is
stopped, interrupted or failed -, so it drains; the idle stop (§3.5) stops it once no session was active there for
`decisions.idle.vm_s`, and a stopped closed VM is restarted only for a session tied to it or a resume as the last resort.
The state is kept in the runner store, survives a restart of the runner and ends with `vm uncordon` or by itself once
the VM is deleted or replaced (the pool task's `replace_pass` removes it, `runner.vm.cordon_ended`; a closed VM moved
by the golden switch is replaced and so opened).
Shown in `agent-runner status` (`runner.status.vm … cordoned=`) and as
the gauge `agent_runner_vm_cordoned{vm,wg}` (08-monitoring.md).
The hub does not know the state: it may still choose
this device for a session of the workgroup, and the runner then places it on another VM (ADR-075 addendum 10, open
point).

**Slow starts** (reconcile step 56, HOT-42): a session `agent_starting` is looked at every 120 s; while the CPU time of
its sandbox grows (`cpu_usage_usec` of the guest) the start goes on (`agent_start_slow`), up to 1800 s. Without
progress, or after 1800 s, the start timed out (`agent_start_timeout`, metric
`agent_runner_device_start_timeouts_total`, alert `agent-runner-agent-start-timeout`) and the runner tries it again
itself: a session - a main session or a new subagent (ADR-364 addendum 1; the subagent area keeps the child's request
until its agent started, so it is completed again; a child whose request is gone after a daemon restart, or a session
on its test task's own VM, is not set up again) - is set up again once on another VM of the workgroup or a new one
(`Starter.restart`, `ensure_vm` with `avoid`; it stays `agent_starting`, its old guest session is stopped,
`start_restarted`), and when that is not possible or times out as well a main session ends `failed` with
`capacity_exhausted`, so the hub creates the next attempt at once and the task never shows `failed`; a subagent ends
`agent_start_failed`.
What the starts of 1 December waited for: all
sessions of a VM share one guest API process with at most 64 handlers, a tool call that waits for the runner holds
one for up to 33 s, and while the runner answered slowly the VM's reads held every handler - the starting agent's
`initialize`/`tools/list` got `503` and `tools_ready` came minutes late at a load of 40 %.
The fixed 64 was the bug
(owner, 2026-12-01: "wenn es irgendwo zu überlastungen kommt dann ist es ein bug"): the API process now takes its
connections, handlers and model requests from the VM - one connection per 8 MiB of its memory, within its open files,
twice as many handlers, half the handlers for model requests (`agent_guest.capacity`; a VM of 8 GiB: 1024, 2048, 1024)
- and no call that waits for the runner is refused for being one of many.

A VM whose guest does not answer within 2 s is **not measured** and counts as having no room for a new task: a
guest that cannot answer its own metrics in 2 s is the overloaded VM of the finding, not a VM with room ("first look
whether there is room, and if not take a new VM").
The device itself is not measured here: whether a further VM may start is the device admission's (§3.8: free RAM
above the reserve and disk; a session's VM passes no CPU check, ADR-819 §8).
The numbers are no count of sessions; a VM takes as many as its
measured resources allow.

#### 3.3.2 Size of a workgroup VM and its change (HOT-32)

**A VM is sized in CPU cores by the table of its device's class** (ADR-1085, `contracts/vm/packages.json`, `agent_runner.vm_size`): class M6 offers 1, 2, 4, 8 and 12 cores, class M5 1, 2, 4, 8 and 16; each row names the RAM and the disk of that size.
The hub owns the size of a workgroup's VMs: its workgroup field `session_vm_cpus`, sent with every session of the device state as `vm_cpus` (required; an entry without it or with no size of any class fails the list, `sessions.desired`), and with the registration answer of a child as `child_vm_cpus` (to a runner that announced `vm.cpus`).
A new VM of a placement - clone or replacement - has N = `vm_cpus` cores with the RAM and disk of that row of the device's class (a size the class lacks is refused `vm_start_failed` `vm_size_invalid`); a pool VM has the device's `decisions.vm_size.cpus` and is taken only by a placement of that size.
A session whose size the hub named nowhere (not listed, no `child_vm_cpus`) gets only its own or its parent's VM and no new VM (`vm_start_failed` `vm_size_invalid`, logged `vm.placement`).
A new VM made without a placement (the golden switch, the rebuild of a lost VM) keeps the cores of the VM it replaces when the device's class offers them, else it gets the device's `decisions.vm_size.cpus` (`VmManager._kept_cpus`: a VM of a size the class no longer offers, for example 12 cores after the class became M5).
More need than one VM holds means more VMs, through the room check (§3.3.1) and the device admission (§3.8).

A running VM never changes its size and no running session is ended for a new size (Lima fixes CPUs and RAM at the start, ADR-075 addendum 3).
When the workgroup's `session_vm_cpus` changes:

- a running VM of another size keeps its sessions and the preferences of resumes and main sessions (not of a new subagent, ADR-075 addendum 9), takes no new task (`passed_over=…:size`) and stops by the idle rule like any other;
- a stopped VM of another size is replaced by a new VM of the placement's size when its sessions may move (§3.6 rule), else kept for them;
- pool VMs of another size than `decisions.vm_size.cpus` take no session and are deleted at the next refill (`vm.pool_resized`), then refilled at the pool's size (§3.2).

This follows the golden switch (ADR-093, §3.6): the old VM keeps what runs on it, new work goes to the new VM.

#### 3.3.3 The hub's order of the running session VMs (ADR-1872)

The hub decides in which order the running session VMs of a workgroup take a new session, by its soft target of open sessions per VM of a package (today 12 for 4 cores and 8 GiB; `agent_hub.placement.density`, rule E-76: a device decides nothing).
It names the result in the device state as `session_vm_order`: per workgroup ID `{order, withheld}`.
The runner carries it out in step 2 of the placement (`VmManager._choose_once`, `lifecycle.hub_vm_order`) and decides nothing of it:

- the running VMs of `order` come first, in that order, then every other running VM of the workgroup by VM ID (one the hub does not know yet, for example);
- `withheld` is always empty: the hub withholds no running VM from a new session (ADR-3028), so a running VM with room is taken before a stopped or a new one;
  a VM an older hub names there is passed over (`passed_over=<vm>:withheld`) and taken, through the room check, only when steps 3 and 4 give no VM (`_withheld_last`, `_beyond_running`);
- every VM still passes the room check of §3.3.1 before it is taken, and the size, golden, cordon and program rules stay; the placement line names the chosen VM's place in the hub's order (`hub_order=`).

Without the field (an older hub), or for a workgroup it does not name, step 2 keeps the order by VM ID.
The preferred VMs of step 1 (§3.3: a resume's own VM, a pinned VM, a parent's VM) are not affected.
How the hub decides - open sessions, crowded VMs and when it names a crowded VM last - is ADR-1872.

### 3.4 Capacity

The real host is the only limit; there is no count of VM slots (ADR-364, `agent_runner/vm/capacity.py`).
`budget_mib = physical RAM − base need` (4 GiB, or `MEMORY_RESERVE_MIB` when set, §1.3.1); every VM is promised its
memory plus its host share of 208 MiB; the host's real use is read with `vm_stat` as macOS counts it (anonymous less
purgeable + wired + compressor pages; the file cache is free memory the OS gives back, ADR-953):

    real room    = physical RAM − real use − base need − clones in flight − VMs still settling   (hard floor)
    promise room = MEMORY_OVERCOMMIT (2) × budget_mib − memory promised to every VM not stopped
    room         = real room                             (with a reading; no count bounds it, ADR-2928)
    room         = min(real room, promise room)          (without a reading the promise is the real use)

A VM settles while it boots, for the `START_S` (30 s) a booting VM holds its core in (§3.8) - a clone or restart, a warm pool VM added or handed to a session,
a work, browser, test or CI VM started, resumed or handed over from its warm pool (`Admission.settling_mib`) - and a
work VM pool entry while it boots: its guest has not touched its memory yet, so it counts with its whole memory and
host share beside the reading, as long as the VM still holds its memory (deleted or stopped, it counts no more).
No number of VMs decides (ADR-2928): `max_vms` (MEMORY_OVERCOMMIT × RAM in VMs of 2 GiB with their host share) only
sizes the daemon's open files and processes (`files.need`).
The free RAM the hub judges by (`memory_free_mib`, `memory_measured_free_mib`) counts the warm VMs nobody uses yet as free: a start takes one of them or they are given back for it.
A new VM fits when its memory plus host share fits into the room; what idle work VMs yield (§3.7) counts for a
workgroup VM, not for the warm pool's refill - with a reading by their configured size, at most the real use, and once
they gave way the workgroup VM's start reads the room again and is refused with `memory` when it is still short.
Stopped VMs hold nothing (RAM is returned on stop; Spike A
high-water-mark finding).
Reported in every heartbeat (`capacity`, `02-data-model.md` §2.1) with true values:
`vm_memory_budget_mib` the RAM above the reserve, `vm_memory_used_mib` the real use and `pool_ready` the warm VMs that are ready.
It names no number of VMs the device could hold (`contracts/changes/VM-SLOTS.md`).
**Disk (#1855, `contracts/changes/DISK-MEASURED.md`, ADR-1085 addendum of 2026-12-19 to D3):** the device measures and the hub decides (rule E-76), the same on every class: no host reserve, no class exception and no quota of the device's own.
The runner reports per volume the free space of the APFS container of the VM storage (the one of `$LIMA_HOME`, which the volume of the work VM slot homes shares); what the host holds (macOS, the images, the store) is already out of it.
The room of a new VM is that free space less a reserve and less the VMs being made since the measurement ([ADR-2928](../adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md), `vm.diskfit.Figures.room_mib`):

    room = free space of the container − reserve − VMs being started      reserve = a tenth of the container, at least 20 GiB

A VM being started is charged what a start is expected to take: its nominal disk, at most 16 GiB (`diskfit.start_gib`).
That is every clone and pool VM in flight, every restart until it ended (`Pool.disk_reserved`), and every VM whose row still says that it is being made (`workvm.records.disk_starting`).
The hub and the runner compute this room with the same formula and the same constants (`agent_hub.scheduler.diskroom`; a test compares them), so the runner's last check refuses nothing the hub's figures allow.
What the disks may still grow to (`disk_container_growth_mib`, `disk_work_growth_mib`, still reported) and how many VMs there are decide nothing.
The reserve takes what running VMs write further, and a disk that runs short gives space back before the reserve is used up.
While the room holds no further start of 16 GiB, the pass `space_pass` of the task `workvm` gives one unused VM back per round (a warm work VM, a warm workgroup VM, then the oldest stopped work VM; `runner.workvm space_given_back`), and no warm VM is filled until two starts fit.
Running work is never ended for space.
A clone or a restart that does not fit is refused `capacity_exhausted` with the reason `disk` (`vm.slot_refused ... disk_room_mib= need_mib=`), the warm pool fills only what the room holds, and a work VM waits (`disk`, §3.8).
The resume of a stopped work VM is not checked: its data lies there already.
A session needing a
new VM goes through the device admission (§3.8), which checks no CPU for it: the disk first, then the room - when only idle work VMs hold
it, they give way (`RECLAIM`, §3.7); else a pool VM is given up, idle work VMs are stopped, or the least recently used
idle VM of another workgroup (no running or suspended session younger than `decisions.idle.vm_s`) is stopped; else the
request fails with `capacity_exhausted` and the reason `memory` (the hub then
re-schedules: a new main session of the task, `03-api.md` §4.6.2, ADR-049; the refused session ID is never started
again).
A device without a ready golden and without a VM (a new one that
still builds its first golden, ADR-074 amendment KOR-67) reports no free RAM (`memory_free_mib` and `memory_measured_free_mib` 0) and
`pool_ready = 0`, so the hub places nothing on it until the golden is ready.

**Own devices build on demand** (rule of HOT-50: a VM when one is needed; `agent_runner/vm/on_demand.py`).
An own
device (kind `org`) builds no golden and keeps no warm VM until a VM session needs one: it may never get one.
Its
maintenance run builds and renews the golden only while the marker
`<runner home>/golden-wanted` exists (else the golden state `on_demand`); the runner writes the marker when a session
needs a new VM and no golden is ready (`capacity_exhausted` `golden` as above) and starts `agent-runner image build` at
once.
Until then the device reports its real room, so the hub may place the VM session that is the demand; while the
demand waits for the build it reports no room like every device without a golden.
The pool fills only from a ready
golden, so the first VM session brings the warm VM of the ADR-009 addendum with it.
After the update an own device
without the marker on which no VM session ever ran removes its pool VMs and goldens (`vm.on_demand_removed`); one where
a VM session ran gets the marker and keeps its golden.
Platform devices are unchanged.

The capacity report also carries (all optional for the hub, ADR-075): `cpus` and `memory_total_mib` of the host,
`disk_free_mib` of the volume holding `$LIMA_HOME`, `vms_running`, `sessions_active` (occupying sessions),
`work_vms_running` (VMs of other runner areas, e.g. work VMs; areas report them through
`<area>/capacity.py:USAGE`, which returns their VM count and the memory they hold, both counted against the
budget), and every input of the capacity warning (`contracts/changes/CAPACITY-STATE.md`):
`memory_free_mib` (the room as far as the memory goes, at most the RAM above the reserve), `memory_measured_free_mib`
(the real room alone),
`memory_promised_mib` with its bound `memory_promise_max_mib`, and the work and CI VMs waiting in this device's queue
with their RAM (`vms_queued`, `memory_queued_mib` - `Admission.queued`, `Admission.queued_mib`; the hub names the
queue as a reason of the capacity warning when it leaves too little, and orders no devices by it).
The former
settings `sessions_per_vm` and `vms_max` and the counters `vm_slots_total` and `vm_slots_free` are no longer reported
(the hub drops those of an older runner, `contracts/changes/VM-SLOTS.md`), and the
two counters of DEVICE-CPU, `cpu_load_pct` and `cpu_load_max_pct` (the 1-minute load average per core and the
admission's bound), left the heartbeat with ADR-819: the runner sends no verdict of its own about its CPU.
The
signed enrollment body keeps the five former counters, with 0 for `vm_slots_total` and `vm_slots_free`, until every
runner verifies the form with three (`agent_runner.decisions.UNKNOWN_SLOTS`, `contracts/changes/VM-SLOTS.md` step 2).
The runner announces `log.capacity` for that, and the hub keeps a certification with three counters out of the platform log until every active device does.
The live channel announces `log.org_assign` and `vm.choice`
(`Agent-Features`, ADR-075).

**The load measurement** (rule E-71, ADR-819 §2; `vm/hostload.py`, called by `VmManager.report`).
With every
regular heartbeat - every 15 seconds (`sync.ws.HEARTBEAT_S`), the owner's interval - the runner measures two figures of
the whole device and reports them as `cpu_use_pct` and `memory_use_pct`, whole percentages from 0 to 100, rounded half
up, both or neither.
Only the regular heartbeat measures: a heartbeat sent early because a VM changed its state
(`WsClient.beat_soon`) reads no counters and carries no measurement (`VmManager.report(measure=False)`), and it never
moves the regular one, which stays due 15 s after the previous regular one, also over a reconnect
(`WsClient._due`) - so there is one measurement over a window of 15 s every 15 s. Of a heartbeat split into several
frames only the first frame carries the measurement (`sync.ws.split_heartbeat`).
The two figures:

- **CPU use**: the busy share of all cores over the time since the previous measurement,
  `100 x (1 - idle_delta / total_delta)` of the kernel's cumulative CPU time counters - not the load average, which
  counts waiting threads and exceeds 100 %. macOS: `host_statistics(HOST_CPU_LOAD_INFO)` of the Mach kernel read
  through `ctypes` (the tick counters user, system, idle and nice over all cores; they are 32 bits wide, so the
  difference is taken modulo 2^32).
  Linux: the first line of `/proc/stat`, idle is `idle + iowait`.
  The first
  heartbeat after the runner starts has no previous reading and carries no measurement; so does one whose counters
  cannot be read, went backwards or did not move.
- **RAM use**: `100 x (total - available) / total` of the host. macOS: anonymous less purgeable + wired + compressor
  pages of `vm_stat` (ADR-953)
  (the reading the admission takes for the capacity, `vm.capacity.measured_used_mib`) over the installed RAM, only
  when the newest probe succeeded (`vm.capacity.fresh_used_mib`): the stand-in of `VM_STAT_HOLD_S` for a failed probe
  is an old figure and no measurement, and a reading that cannot be true gives none.
  Linux: `MemTotal` and
  `MemAvailable` of `/proc/meminfo`.

The measurement starts no thread and no process and waits for nothing, so it runs on the event loop with the
heartbeat.
The runner only measures and reports (E-62): it computes no score and compares the figures with nothing.
**What the hub places by** (`03-api.md` §4.6.2): the hub computes the device's load score, the larger of the two
figures, stores every measurement and places a new session on the eligible device with the smallest occupancy once it
takes the work, then the lowest stored score, then in turn (ADR-1452); the runner reports and decides none of it.
A device whose heartbeat carries no measurement keeps its older score, which
stops being fresh after 30 seconds; such a device takes no new session until it measures again.

### 3.5 Lifecycle rules

- Idle stop: no session in `working|idle|prompt_delivering|…` for `decisions.idle.vm_s` → `limactl stop`.
  The hub names a shorter `idle.session_s` and `idle.vm_s` while other sessions wait for room (ADR-4588); the runner reads both at each use.
- Workgroup unassigned (also by `device_unassign_org`), workgroup archived, org removed this device, device
  decertified: stop sessions (`stopping` reason `unassigned`), `limactl delete -f` of every VM of the workgroup, delete scope keys of that workgroup after rotation is
  observed or immediately when removed from the org.
- Golden upgrade (ADR-093, §3.6): a workgroup VM keeps its golden version for its lifetime and is replaced by a VM
  of the newest ready golden once it may move – by itself (§3.6) or at the next start of the stopped VM (§3.3 step 4).
  The new VM is assigned before the old one is deleted.
  The switch of §3.6 leaves it stopped until a paused session resumes there, and a VM without paused sessions gets no
  new VM at all.
  A later main session of the task, and a
  `suspended` session whose VM is gone, continues the original conversation from the task's newest context
  checkpoint (§6.6, ADR-072); only when no checkpoint can be restored does its harness say to read the history with
  `get_task_messages` (reported emergency path, `03-api.md` §4.6.3).
- Pool VMs of a retired golden are deleted and refilled.
- Startup reconciliation: `limactl list --json` vs `runner.vm`; unknown `arp-*` instances are deleted (one Lima
  refuses to delete is logged, `vm.unknown_delete_failed`, and reconciliation continues; the empty directory of an
  interrupted clone is removed); known instances missing in Lima are marked `deleted`.
- Missing instance at run time (HOT-38): when the health probe fails and Lima knows the VM's instance no more, or a
  stop or restart finds it gone (`LimaNotFound`), the VM is never restarted or put back to `running`: its sessions
  are handled by the session area (`vm_lost`: a suspended session and one being resumed are left alone, a working
  or idle main session becomes `suspended` with reason `vm_lost`, a session still starting and a child that was
  not resting fail `guest_unreachable`), the row is deleted (`vm.instance_missing`) and the pool task makes a fresh VM
  of the newest golden for the workgroup unless it has a shared VM again (`rebuild_pass`, pool or clone, never by
  stopping another workgroup's VM; recorded in `runner.golden_switch`).
  A lost VM on which no session waits to continue gets no new VM either (`vm.rebuild_unneeded`).
  A choice that met the missing instance (a
  start or resume, §3.3) goes on with the next candidate or a fresh VM; the sessions continue from their checkpoints
  (§6.6).
  A VM made for one task (§3.10) is only deleted.
  The health probe reads running VMs only, so task `vm-pool` looks for the `stopped` ones after every refill (`missing_pass`, ADR-093 addendum PR-4761).
  It compares them with one `limactl list` per pass (none without a stopped workgroup VM), looks a missing one up again by its name under a claim that waits for nobody, and then treats it the same way.
  A listing deletes nothing when it failed (`vm.listing_failed`) or names no instance of any VM or golden the store knows (`vm.listing_implausible`).
- Replace by hand (HOT-38): `agent-runner vm replace VM_ID` (§1.2) – the steps of §3.6 also for a VM on the newest
  golden; no `upgrade` status is reported for it.
  The VM is closed for new sessions while the request waits.
- Close by hand: `agent-runner vm cordon VM_ID` (§1.2) – the VM takes no new session and drains (§3.3.1 "Closed
  VMs"); `vm uncordon` opens it again.

### 3.6 Switch to the newest golden (ADR-093, KOR-70)

A live workgroup VM (`running` or `stopped`, not made for one task, §3.10) whose golden is not the newest `ready` one
is *outdated*.
An `idle` main session works no more than a suspended one (HOT-38): once nothing else holds the VM,
the switch pauses it first (retire hook `pause`, the prompts area: the guest's `suspend` as after
`decisions.idle.session_s`; never a session with an open prompt, the main orchestrator's session - except the hosted
orchestrator's main session the hub marks `orchestrator_kept` whose state is kept (§17.7) - or a session a person's
terminal is attached to, ADR-544) and judges again; one
that cannot be paused holds the VM as `session_active`.
It **may
move** when every session on it that is not `stopped`/`failed` is a main session in `suspended` whose newest context
checkpoint is complete: not due, taken with workspace state `git` (git holds the whole workspace, ADR-072 addendum
2026-12-12) - or `full` or `empty` of a checkpoint sealed before - (`runner.context_session.
checkpoint_state`, written with every taken or identical checkpoint, `dropped` when a request ended without one), its
newest object in the local cache and no failed restore from that object (retire hook `checkpoints`, §6.6) – or that
has nothing to save (HOT-24): it never worked (no prompt accepted for it on this device, `runner.prompt_delivery`) or
its newest request found no complete turn and it never had a checkpoint (`nothing`: guest `state_conflict`, archive
`context_incomplete`).
Otherwise it is *held*; each cause is reported with `since` (persisted, `runner.golden_switch_hold`):
`session_active` (a session that is not paused, also the main orchestrator, which is never suspended - except the
hosted orchestrator's main session of §17.7, which the switch pauses once its state is kept; at the last
check before the stop also a paused session whose agent unit still runs, or without `session_id` a VM whose agent
units cannot be read, step 3 below), `subagent` (a
child on the VM that has not ended: it has its own workspace and no checkpoint; it ends with its turn,
`subagent.stop`, its parent's end, the task's close or the runtime setting - and since ADR-075 addendum 9 no new
subagent is placed on a VM of an older golden while another VM can be had, also when its parent works there, so the
VM drains.
A *resting* child - `suspended`, its parent `suspended`, ending or ended, or `idle` on this VM, or without a row on
this device and resting by the hub's word - holds only
until the switch ends it, see below; ADR-093 addenda PR-540 and PR-4761), `checkpoint_due`, `checkpoint_missing`,
`workspace_incomplete` (`git_unsaved`: work git does not hold - changed, deleted, outside or unread entries -, which
ends when a later checkpoint is complete (the session commits and pushes) or the session ends; or a workspace that
could not be counted, which ends only when the session ends - a person ends the session in its task to release the VM,
and a switch by hand (`Switch now`, ADR-093 section 5) does not override this hold: a walk above 100 000 entries
(`files.MAX_ENTRIES`), reference lists above the guest's request limits (`TREE_DIRS_MAX` directories or
`TREE_FILES_MAX` paths), reference lists above `TREE_REQUEST_BYTES` encoded with the file modes in each form the guest takes, an export the guest refused as too
large with them (`size_exceeded`, taken again without them), or a repository whose commit's tree the runner could not
learn (`gittree.record_unknown`: the parent of a `github.commit` had no recorded tree and GitHub did not list it;
as the one exception, this cause also ends before the session's end: the next `github.commit` on the commit whose
tree is unknown (the branch head after its push) records a whole tree, and after that commit's push the next
checkpoint is counted and can be `git`; a `github.checkout` of the directory records a pushed whole tree, so the next
checkpoint is counted at once) -,
a walk the kernel broke off, and an older guest's export that left its workspace out above `decisions.context.workspace_mib`
(`omitted_too_large`); for a checkpoint sealed before: above `decisions.context.workspace_mib` or 100 000 entries, or entries
left out),
`checkpoint_impossible` (HOT-24: the guest refused the export `not_found` – also a guest without the export route –
or `size_exceeded`; stored as `impossible` with `impossible_reason` and the accepted prompts at that moment; no request
makes the session due again until it worked again; with `checkpoint_at`, the save it would continue from), `capacity`,
`switch_failed`.

Task `vm-pool` runs the switch after every refill (60 s and after every assignment), requested VMs first, each under
a claim on the VM (`vm/claims.py`; a session start waits for it at most 30 s, §3.3, and then chooses the new VM):

0. *Resting children* (ADR-093 addendum PR-540): a `suspended` child whose parent is `suspended`, ending or ended, or
   idle on this VM (paused first, above), *rests* unless the subagents area keeps it (retire hook `rests`,
   `Turns.rests`): its lock is held (an instruction is being handed over), its newest instruction's turn has not
   ended, or its parent waits for a prompt (the exception of the idle suspend) or for the continuation of a turn the
   platform interrupted (an open, `interrupted` credit or model-quota pause, or a continuation after a retryable model
   error that is still due, `runner.turn_retry`), or an ancestor above its parent does not rest the same way (every
   ancestor must be known, not kept for these reasons and `suspended`, ending or ended: a working grandparent may
   instruct the parent, which may instruct the child).
   A parent or an ancestor without a row on this device runs on another device, or its row is gone.
   Whether it rests is the hub's decision (ADR-093 addendum PR-4761): the device state names the child with `parent_rests` (`03-api.md` §6.1).
   The hub names a `suspended` child while its parent and every ancestor are `suspended`, ending, ended or unknown to the hub, and none of these reasons keeps a `suspended` one:
   - a prompt waits for it, or an instruction routed to it is open;
   - its turn is continued later: after a model error (`retry_wait_until`), after a credit or model pause that cut it, or after its device failed;
   - an instruction it gave (`subagent.instruct`) is `accepted` or `executing`.

   The hub does not name a child to which an open instruction is routed, nor one whose own turn is continued later for the same reasons.
   It does not name a child either while the child's device reports a job running in one of its work VMs.
   The device likewise keeps a child with an open prompt or a continuation of its own, whatever its parent does.
   It also keeps every resting child, whatever the hub says, while a job the child started runs, or any job runs in a work VM the child's end would delete: its session VM, and the task VM when no other session of the task stays (ADR-093 addendum PR-5102).
   A session that is `stopping` does not stay.
   A job of a session below the child, or in a work VM of one, keeps the child as well, because the child's end ends them too.
   For a session below it on another device the hub says so: it names the child with `jobs_below` while a job is reported running at any depth below it, and then never with `parent_rests` (ADR-093 addendum PR-5503).
   Once the work VMs answered, the device reads again which of them would go, and asks the ones that came in meanwhile before it ends the child.
   It asks those work VMs in `rests` and again in `release`, directly before the end; no answer within 5 s for all of them together and an unreadable answer count as a running job, and the next pass of task `vm-pool` tries again.
   A call that may start a job, and a start of a work VM in flight, count as a running job; the device looks for them after its last wait.
   From then on a call of a session that goes starts no job (tool error `unavailable`).
   It may start one again only once the child's row says that the child stays; when that row could not be read, the slot pass reads it (§3.7).
   A task VM that another session leaves while the child is being stopped stays as long as a job runs in it; the slot pass deletes it afterwards (§3.7).
   The device still keeps a named child while an instruction is listed for it or being handed over, and for every reason above that it sees itself.
   Without the field - an older hub, no device state yet - such a child holds the VM as before.
   A resting child does not keep the VM
   through steps 1 to 3.
   As the last step, once the VM is stopped and nothing else keeps it, the switch ends the
   resting children (retire hook `release`, `Turns.release`: the same check again under the child's lock, never
   waited for; then the end of `subagent.stop` and of a parent's end, `stopped` at once on the stopped VM, which is
   not started for it; `vm.golden_released`), judges again and then goes on with step 4 (the new VM, or none).
   The parent learns it
   at its next prompt: a `subagent.finished` notice of its own for this end (a ping ID distinct from those of the
   child's turns), `get_subagent_result` answers `stopped` with the last turn's `final_text` and `instruction_id`,
   `subagent.instruct` and a further `subagent.stop` answer as for any ended child (`not_found`, `{state:
   stopped}`).
   Lost is what only the child's own workspace held and its conversation - as at a parent's end; its
   result and everything it pushed stay.
   A child that works or is `idle`, a kept one and a child whose parent works
   (or is idle on another VM) still hold.
   **Bound:** the subagent holds of a resting task end in the pass (≤ 60 s)
   after its sessions rest, nested children included: a child rests the hub's decision `idle.session_s` (ADR-820) after its
   last turn and its parent the same time after its own (or at once when the parent is idle on this VM).
   For a parent on another device the bound is the next device state after the hub's decision (≤ 30 s, §2.1) plus one pass (≤ 60 s).
   The release reads the newest device state again, so a parent that resumed or an instruction listed since then keeps the child.
   An instruction that arrives after the child's end is refused `not_found`, never lost silently.
   The VM then
   moves in that pass unless one of the other holds and steps of this section keeps it (checkpoints, `capacity`,
   `switch_failed`, with their own bounds and backoff); when making the new VM fails after the end, the children
   stay ended and the VM moves at the next attempt;
1. a hold by a session, an incomplete workspace or `checkpoint_impossible`: nothing happens – the VM is neither started
   nor stopped for the switch.
   On a VM whose guest is below the minimum (§3.9) the switch covers
   `checkpoint_impossible` by itself when no session there works (all paused, idle ones paused first, resting children
   ended first, no other child) and
   each such session has a checkpoint of itself or its task to continue from (`vm.guest_outgrown`, HOT-38); a session
   without any checkpoint still needs a request by hand;
2. a stopped VM held only by due or missing checkpoints is started to take them (when there is room without
   stopping another workgroup's VM; attempts 5 min apart, doubling, at most 3 until a new request by hand or until
   the VM ran for its sessions; kept across restarts in `runner.golden_switch_attempt`, HOT-24);
3. a running VM is stopped – the retire hooks take the final checkpoints of its sessions – and judged again; a hold
   then leaves it stopped as it is.
   Right before `limactl stop` the agent units that run in a VM with live sessions
   are read (`VmManager.active_agents`): a unit of a session on the VM that has not ended, or a VM that does not
   answer the read (at most 3 passes in a row, then the store decides, `vm.golden_stop_unread`), leaves the VM
   running and the switch `waiting` (`session_active`, `vm.golden_stop_held`); a unit of an ended session holds
   nothing (`vm.golden_stop_strays`) and ends with the stop (ADR-093 addendum of 2026-12-04);
4. a VM without a paused session to carry over is deleted without a successor (`vm_state` `deleted` without
   `replaced_by`, `vm.golden_retired`); the workgroup's next session start makes a VM of the newest golden (§3.3 step 5).
   Otherwise a pool VM of the newest golden, else a clone (no other workgroup's VM is stopped for it), is assigned,
   `runner.golden_switch` records it, and it is stopped again unless a session lives on it; then the old VM is deleted
   (`vm_state` `deleted` with `replaced_by`).
   So a switch never leaves more running VMs, or more disk and memory promised to running VMs, than it found.
   A failure deletes nothing (`capacity`, `switch_failed`; next attempt after the backoff).

The paused sessions keep their `vm_id`; their next prompt resumes them (§6.3) on a VM of the workgroup – normally the
new one – restored from the checkpoint; the restore note says "on the new version of the workgroup VM (it was updated
while the session was paused); your workspace starts empty, because the platform stores no copies of code - git holds
it …", followed by the repositories to check out and what git did not hold (ADR-072 addendum 2026-12-12; before it, of
a checkpoint that still carried the workspace: "… your files were carried over"), and the audit
`session.context_restored` carries `moved: golden`.
The resume restarts the stopped successor (§3.3 step 4).
The status goes to the hub with
`vm_state` (`upgrade`, `null` once current) whenever it changes, only to a hub whose desired state names `vm_switch`
(an older hub refuses unknown fields).
The desired state's `vm_switch` lists the VMs a member with administration
rights asked to switch now (`POST /v1/workgroups/{wg}/vms/{vm}/switch`); reconcile step `vm_switch` (order 85) hands
them to the switch, which applies the same rules – with one exception (HOT-24): a request covers the
`checkpoint_impossible` holds the device had reported before the time of the request (`vm_switch_at`, only from a hub
with `vm_upgrade_version` ≥ 2); those sessions move and continue without the state of the old VM (from the newest
checkpoint of the session or its task, else fresh).
The requests taken over are kept in
`runner.golden_switch_request`, so a request still listed after a restart is no new one.
Without a request such a VM
stays as it is, and a start of the workgroup restarts it (§3.3 step 4).

### 3.7 Work VM slots (ADR-059 addendum 4)

> Target of [ADR-5898](../adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)): a work VM that has done its work is deleted completely, no idle work VM is stopped with a kept disk, and only a work VM its session expressly ordered kept stays, stored centrally and not on a device.
> This section changes with the pull requests of steps 3, 5 and 6 of ADR-5898 and describes today's state until each of them is merged.

Today's state that [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) removes: the slot accounts on macOS go (hard limit L6); every VM runs as the launcher's one account, and the boundary that replaces them is open decision O-2020-2.

Work VMs (13-work-vm.md) run in slots, one macOS account with its own Lima home and pinned SSH port each (13 §6.1).
The slot assignment of `agent_runner/workvm/manager.py` is the only mechanism that hands out and frees slots; a slot
counts only while its VM is needed, and **the free resources, not a fixed number, decide how many run**:

- **Slot accounts** (`workvm.accounts.slot_count`): as many work VMs of one core as the device's admission could ever admit
  (`(RAM - reserve) x MEMORY_OVERCOMMIT / (2048 + host share)`, at least 1, at most 250 - the port range of the
  accounts and the store's checks, migration `0067_workvm_slot_range`) - isolation units, not a number of what may run:
  they never limit before the resources do; when every account is held while the host has room, a ready pool entry or
  the least recently used idle VM gives its account back at once (`_free_a_slot`, stopped `idle`, disk kept; owner,
  2026-12-03).
  `agent-runner workvm install` creates
  them (again after more RAM: it adds the missing ones); the daemon offers work VMs once the first slot account exists
  (checked at the first use, once per daemon).
  The former `WORKVM_SLOTS` and `WORKVM_MAX_PER_TASK`/`_OWNER`/`_ORG` are
  gone (§1.3).
- **Admission** (`WorkVms._fits`, for every new or restarted work VM, browser VM, test run VM and the work VM pool): the
  device admission (§3.8) as kind `work`: the VM's RAM fits into the RAM above the reserve that the workgroup VMs
  (also those being started) and the work VMs leave, less what waiting requests of a kind with fewer active instances
  (or of the same count and older) need, enough cores are idle (§3.8: the host's reserve and 1 core for a session's
  start above the 1 core the VM's boot takes) - for a request waiting in the queue the CPU holds it back only while
  another start boots (`Demand.booting`: on a busy host the starts go one after the other at its pace; the pool
  refill, a look and a CI VM keep the hard bound) -, its disk fits by the device's measured figures (`_disk_fits`,
  #1855; no quota), and a slot account is free or an idle VM gives one back.
  Otherwise the request waits in the queue (below).
  A workgroup VM reserves its
  slot under the device's lock and gives room back (Lima stops, pool deletions, idle work VMs) outside it, under its
  own `room_lock`: no work VM start waits for another VM's stop.
- **Idle and speculative VMs give way**: the running task and session work VMs and the work VM pool are reported as yielding
  (`Usage.yielding_vms`/`yielding_mib`, `workvm/capacity.py:USAGE`): they take no room of a workgroup VM (`memory_free_mib` of
  the capacity report counts what they give back as free; `work_vms_running` still counts them).
  A workgroup VM start (§3.4
  `_free_slot`) whose slot is free only because of them asks the areas' `RECLAIM` for the RAM of a pool VM (`decisions.vm_size.cpus`)
  (`vm.slot_from_work_vms released_mib=`): `WorkVms.give_way` drops ready work VM pool entries (not while the volume of
  the slot homes is away: they stay then, 13-work-vm.md §6.1, HOT-25), then stops idle work
  VMs (no job and no call in progress, and either not used for `decisions.idle.workvm_s` or without a working session
  that may use it - its own session for a session VM, any session of the task for a task VM, `suspended` and final
  ones do not count; `workvm.state` `stopped`, reason `idle`, disk kept), least recently used first (`runner.workvm
  gave_way need_mib= released_mib=`).
  Running work is never ended for it (HOT-32): a working session between two tool
  calls keeps its VM with its services and background processes; a VM with a job or a call in progress keeps running -
  the stop checks both again under the VM's lock and backs off, and a call counts before it reads the VM's state - and
  the session waits for room or is placed again by the hub.
  The workgroup pool refill
  uses only free RAM nobody holds or waits for (`Capacity.room_now_mib` less the waiting requests' RAM).
  Run and browser VMs are not yielding.
  Today a work VM never runs
  on another device than its session (ADR-059 decision 11): an open deviation, never a rule, since the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22, ended by ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md); a request that does not fit waits; the hub places new
  sessions on the eligible device with the lowest reported load score (ADR-819 §4) - the reported capacity only says
  whether a device has room for the session at all.

- **Held** by a work VM in `starting`, `running`, `stopping` or `deleting` and by a warm pool entry
  (`workvm.records.SLOT_STATES`; unique index `workvm_slot_held`, migration `0042_workvm_slots`).
  A `stopped` VM keeps
  its disk in its slot's Lima home and holds neither the slot nor RAM.
- **Decisions of the hub** (ADR-820): `decisions.idle.workvm_s` (default 600, 60–604800) and `decisions.idle.workvm_keep_stopped_s` (default 86400,
  600–2592000).
- **Freed at once** when the task is closed (reconcile step `workvm`, `task_closed`) or the session ends (observer of
  `session.state`, `session_ended`; the task VM when no session of the task is active any more).
- **Never kept stopped** ([ADR-5782](../adr/5782-a-work-vm-works-or-is-deleted.md), 13-work-vm.md §7): where the points below stop a work VM, the runner deletes it (reason of the stop), and a stopped VM that still exists is deleted by the next idle pass without the keep time.
- **Freed when idle**: every minute the idle pass stops (`limactl stop`, `workvm.state` `stopped`, reason `idle`) a
  task or session VM with no tool call for `decisions.idle.workvm_s`, no running job (`workvm-job list`) and no call in
  progress.
  Idle is the runner's activity record (the start and the end of every call), never CPU.
  Run and browser VMs
  belong to their owner (13 §12, §13) and are not stopped here.
  The idle pass, the browser idle pass, the slot pass,
  the sweep, the pressure pass, the pool refill and the credit stop are held while the volume of the slot homes is
  away (13 §6.1, HOT-25).
  The exception is a VM the hub placed on another device (ML-18, 13 §8), which has no disk on that volume: the credit stop and the browser idle pass still end it.
  A VM whose job list cannot be read is stopped only after a fresh look finds the volume in
  place and no look found it away since the list was asked for, and only when the job list asked again after that look
  names no running job - a list that fails again counts as none only when one more fresh look after it finds the
  volume in place and no look found it away since it was asked (`deletion_held step=idle_pass ...
  cause=volume_not_in_place|volume_was_away|look_failed`, 13 §6.1; a look that raised holds that VM).
- **Stopped VMs**: the next tool call or `workvm.request` of the session starts it again with its disk (`created`
  again, `created:false`).
  It starts only in its own slot (its disk is in that slot's Lima home; the host filter opens
  only that slot's port for it): it waits in the queue until that slot is free and its RAM fits; a ready pool entry in
  that slot gives the slot back.
  Before the queue it waits for the volume of the slot homes as a new start does (a
  `workvm.request` up to 90 s, a tool call not) and the VM stays stopped: a `workvm.request` is answered
  `workvm_unavailable` with the volume's sentence, a tool call the tool error `unavailable` with "The stopped work VM
  could not start yet: " and that sentence; no pool entry gives its slot back while the volume is away (13 §6.1).
  A VM
  that does not start is deleted (`failed`) and the call obtains a new one - one whose instance Lima did not find only
  when a fresh look finds the volume in place and its slot listed again lacks it, and one whose start failed otherwise
  only with the volume in place, else it stays stopped (`deletion_held step=resume`, answered as above - when the
  second listing failed or still names the instance, with the sentence that the stopped VM could not be started yet
  and is kept instead of the volume's; 13 §6.1); a
  call whose stopped VM still waits when the queue time ends answers `unavailable` ("The stopped work VM could not
  start yet: …") and the VM stays stopped.
  A stopped VM whose slot another VM holds is deleted without the mark `deleting`, which holds the slot (`runner.workvm deleted ... slot_held=true`); when Lima fails it stays stopped, and its release answers `upstream_error`.
  A stopped VM is deleted after `decisions.idle.workvm_keep_stopped_s` (`idle`), with
  its session or task (above), when the measured disk room is short for a waiting request (the oldest first, `idle`),
  and at a restart.
  Every deletion is a `workvm.state` `deleted` event with its reason: nothing goes silently.
  Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) no `workvm.state` or `workvm.run` event is written, here and wherever this document names one: the runner's log names every deletion with its reason (`runner.workvm deleted`).
- **New VMs** take the free slot with the fewest stopped VMs (then the lowest number), so the own slot of a stopped VM
  is mostly free when it is needed.
- **Central admission** (WORK-START, 13 §2, 03-api.md §6.1): a runner connected to the hub keeps no queue of its own for the new work, browser, test run or CI VM of a task's session.
  The request holds a ticket at the hub (`WorkVms._central_start`, `POST /v1/device/work-start`) and polls it every 2 s with `poll`, or after the `poll_after_ms` the answer names (`manager.poll_after`, ML-19); the runner reserves no place, slot or RAM while it waits (`WorkVms.hub_calls` keeps only the handle to cancel it).
  On `grant` the runner makes one physical check with its own admission (below, §3.8); a start that does not fit gives the grant back with `refuse`, and the hub decides again.
  On `moving` the hub has asked to release the task's session to another device (§6.7), and the request waits for that.
  A poll the hub does not answer (transport, 429, 5xx) is asked again with the same ticket and action; a refusal of the hub (an older hub without the route answers 404) ends the request with `workvm_unavailable`, retryable.
  At `decisions.queue.workvm_s` the request answers `timeout` (retryable, `retry_after` 61 s, `ASK_AGAIN_S`: no place is kept on the runner, and the next request asks the hub again at once); a cancel, a failure or the end of the boot closes the ticket with `close`.
  A request that can start only on this device - the resume of a stopped VM in its own slot, a login VM - gets one physical check without a ticket; without room it answers `timeout`, retryable, and a stopped VM keeps its disk.
  A central image build carries the hub's placement already and reports a refusal through the build protocol.
  Places, the estimate, the `runner.workvm_wait` mirror and the FIFO order below remain only for a runner without a hub (`Deps.start_request` None, the harnesses).
- **Queue** of a runner without a hub (`decisions.queue.workvm_s`, 13 §2): requests wait in the order of their place.
  The place belongs to the task
  or session (`workvm.manager.Place`), not to the request: a request that timed out keeps it for the wait its answer
  asks for before the next request (`retry_after`, `decisions.queue.workvm_s` + 61 s) and another `decisions.queue.workvm_s`
  (31 minutes by default, `_kept_seconds`), and the next request of the task or session within that time stands where
  the first one stood - in the queue and in the device's admission (its age).
  A kept place holds nobody back while no
  request of it waits.
  Only the request after a time-out continues a place: a request that comes while another one of
  the same task or session waits (parallel test runs, CI jobs) gets a place of its own, so no task keeps its first age
  for ever.
  An implicit start that timed out while no call waited is answered to the next call; its place is kept for
  the same time again from that answer on (once, only while it is still kept, `_renew_place`).
  An implicit start
  cancelled for a larger one of its scope (ADR-390) hands its place on to that one (`_resized`).
  The place ends with
  the VM, another failure, the end of the session or task, or when nobody took it up within the kept time; places live
  in memory, so a runner restart forgets them with the queue.
  The `timeout` answer names the device (the label of its
  `device.profile` in the request's organization, in printable ASCII, else "this device"), the place, how many wait,
  an estimate (the place times the mean interval of the work VMs admitted in the last 30 minutes,
  `Admission.estimate_s`; none when none was admitted) and how long the place is kept.
  A request goes when every
  request before it that has no VM yet is a stopped VM whose own slot another VM holds (it could not start now anyway).
  A request that got its VM no longer holds the ones behind it while it boots - its `starting` row already holds its
  slot, RAM and disk (HOT-42: before, work VMs started one after another, 5-6 minutes in the queue with 310 GiB free).
  Every slot, RAM or place in the queue that becomes free
  (a deletion, a stop, a pool entry dropped, a request leaving) wakes the waiting requests at once; the 2 s poll stays.
  The waiting requests are mirrored in `runner.workvm_wait` (ticket, order, own slot of a stopped VM, since) for the
  status; the mirror is display only.
  Every grant from the queue - a new VM, a pool entry, a stopped VM started again -
  writes its time to `runner.sync_state` key `workvm_granted` (`records.granted`, best effort), which the doctor's
  `workvm_queue` reports with `stuck` (`granted_s`) for the runner release's preflight (ADR-953 decision 2).
  A request
  that is stuck in the queue is the hub's to move (ADR-953 decision 4): the runner answers the release request of a hub that sends `queue_move` or
  `capacity_move` (`prompts.release.answers`, §6.7) and reports nothing new.
- **Reconciliation at start** (task `workvm`, before the first pass, and only after the test runs' reconciliation
  `TestRuns.reconcile`, 13 §12.2; both wait while the volume of the slot homes is away, 13 §6.1, HOT-25): the work VMs of the sessions left over from
  before the restart go on (HOT-42, `runner.workvm adopted workvm_id= state=`): a running VM whose instance runs stays
  `running` with its files and jobs, a stopped one stays `stopped` with its disk, one whose instance stopped with the
  device becomes `stopped` (disk kept), one being stopped follows its instance; a VM of a slot Lima cannot list is
  kept as it is for the slot pass.
  The VM of a test run that is taken up again goes on as well (13 §12.2, ADR-3021).
  Deleted (`restart`) are only the other run VMs, browser and login VMs (their owner went with the
  old process), a start or deletion the restart cut off, and a VM whose instance is gone; every own `wvm-` instance
  without a row too, and the mirror rows of requests of the old process are removed (`runner.workvm waits_cleared
  count=`).
  The slots of all leftovers are listed first; a deletion follows one fresh look at the volume per pass
  and only when no look found it away since the listing began, and a VM deleted because its instance is gone only
  when its slot listed again after that look lacks it too and one more fresh look after those second listings - all
  of them taken at once right after the look, whichever leftover's deletion asks for it first (also an older run or
  browser VM's), so no deletion of any kind stands between the look and the second listings - finds the volume stayed
  in place (a look that raised holds every leftover), else the VM stays a leftover for the next round
  (`deletion_held step=reconcile ...
  cause=volume_not_in_place|volume_was_away|instance_present|relist_failed|not_relisted|look_failed`, 13 §6.1); left
  open is an unmount and a mount back by something else both between the beginning of the second listings and the
  look after them; the orphans follow
  a look of their own.
- **Slot pass** (task `workvm`, every minute after the idle pass; held while the volume of the slot homes is away,
  `slot_pass_held`, 13 §6.1): per slot `limactl list` (a slot whose listing fails
  is skipped this time, `runner.workvm slot_check_failed slot= code=`), then for every row that is not `deleting` (the
  sweep's) and not being started, stopped or deleted right now:
  - instance missing → deleted (`failed`; its open runs `lost`) - only after one fresh look at the volume per pass,
    taken once every slot is listed, finds it in place, no look found it away since the listing began and the slot
    listed again after that look lacks the instance too and one more fresh look after those second listings - every
    such slot listed at once right after the look, before any deletion of the pass - finds the volume stayed in place;
    else nothing is deleted this round (`deletion_held step=slot_pass ...
    cause=volume_not_in_place|volume_was_away|instance_present|relist_failed|not_relisted|look_failed`, 13 §6.1; a
    look that raised holds every VM of the pass, logged once);
  - `starting` without a request that starts it → deleted (`failed`);
  - `running`/`stopping` but the instance does not run → `stopped` (`workvm.state` `stopped`, reason `failed`; disk
    kept); a run or browser VM is deleted instead (its owner obtains a new one);
  - `stopping` and the instance runs (an interrupted stop) → `running` again (the idle pass decides);
  - a `running` or `stopped` task VM whose task has no active session on the device, or session VM whose session is
    final or unknown → deleted (`session_ended`; the end was missed).
    After an end for a move of the workgroup VM (§3.6 step 0) it goes only once no job runs in it.
    The rows of the VMs say so from before the stop on (`delete_reason` `session_ended` while the row is live), so a restart keeps it (ADR-093 addendum PR-5764).
    Only a session that neither ended nor is ending takes this hold away, and only while no session of the task ends for a move.
    Its row is locked and checked again in the transaction that removes the hold, so an end under way is waited for.
    A session that ended without a report of its guest holds nothing after this pass (ADR-093 addendum PR-5608).
    Its hold stays only while a VM of the task, on this or another device, is neither gone nor marked and no session keeps it.
    A session VM is kept by its own session until that ended, the task VM by any session of the task that neither ended nor is ending.
    Log `runner.workvm slot_released workvm_id= state= cause=instance_missing|start_interrupted|not_running|sessions_ended`
    and `slot_settled`.
- **Sweep** (task `workvm`, every minute after the slot pass; held while the volume of the slot homes is away): rows
  left `deleting` are deleted again, and own `wvm-` instances without a row or pool entry go as orphans.
  The rows go
  after one fresh look at the volume per pass, taken before the first row and outside its lock; once a look found the
  volume away since the pass began, the row and the rest of the pass are held (`deletion_held step=sweep ...
  cause=volume_not_in_place|volume_was_away|look_failed`, 13 §6.1; a look that raised holds the rest of the pass).
  The orphans follow a look of their own after their listing (`deletion_held step=sweep orphans=<n> cause=...`).
- **Visible**: the chat shows `stopped` with reason `idle` as one quiet line ("Arbeits-VM angehalten, ungenutzt –
  startet bei Bedarf neu"); the metrics `agent_runner_workvm_slots{state}` (`held`, `free`),
  `agent_runner_workvm_requests_waiting` and `agent_runner_workvm_stopped` (08 §3); `workvm_status` reports a stopped
  VM as `stopped`; the capacity metrics `agent_runner_workvm_memory_free_bytes`, `agent_runner_workvm_cpu_load_ratio`
  and `agent_runner_workvm_disk_used_bytes` (08 §3); `agent-runner status` prints `runner.status.workvm slots= held=
  free= stopped= waiting= oldest_wait_s= memory_free_mib= load_pct= load_max_pct= disk_used_gib=` (no disk quota since
  #1855: the hub allocates the measured disk).

### 3.8 Device admission

ADR-059 addendum 4, ADR-075 addendum 2, 16-ci-runners.md §6.6.
One admission per device decides for every kind of VM
whether it may start now (`agent_runner/admission.py`, `admission.of(context)`, one instance per daemon).
There is no
second mechanism and **no fixed number and no fixed share of what may run**, for no kind: a kind alone on a device may
use it up to 100 %.

- **Fewest active first** (decision of the client, 2026-11-26: "immer der von dem es am wenigsten aktive gibt"): when
  room becomes free or several requests come at the same time, the waiting request of the kind with the fewest active
  instances on this device goes first, on a tie the older request.
  Kinds: `session` (workgroup VMs: active = those that
  hold a slot), `work` (work, browser and test run VMs: active = not stopped), later `ci`; the areas register their
  counts (`Admission.counters`).
  A request that waits holds a ticket (`Admission.waits`: kind, RAM, since): a work VM
  request in its queue, and a session the device refused for lack of capacity as a hold that keeps the age of the
  first refusal until the hub's next attempt starts here, or a placement of the task ends with a VM without a new one
  (a stay of §3.3.1, the older-golden fallback of §3.3: then no next attempt follows; `ensure_vm`)
  (`refused`/`started`, at most `REFUSAL_HOLD_S`, 120 s).
  Since WORK-START the hub keeps the order of the starts of a task's sessions: a refused session start of a task (or of a dedicated VM) leaves no hold here (`admission.requesting` with `central`), and a work VM request of a connected runner holds a ticket only for its one physical check after the hub's grant (§3.7).
  A new
  request may start only with the RAM the waiting requests ahead of it leave (`ahead_mib`, reason `turn`); with room
  for all, all start.
  Within a kind its own queue keeps the order (work VMs FIFO on a runner without a hub, else the hub's order, §3.7); CI requests carry a group
  (organisation, class) and the same rule holds between the groups.
- **One transaction**: the workgroup VM area and the work VM area take the same lock (`Admission.lock`;
  `Pool.slot_lock` and `WorkVms.slot_lock` are this lock) from the check to the row that holds the capacity.
  RAM of
  workgroup VMs being started or filled into the pool counts while they start (`Admission.pending`); the warm pool of
  workgroup VMs fills only room no waiting request needs.
- **Checks** (`Admission.judge`, reasons `cpu`, `memory`, `disk`, `macos`, `turn`): the **CPU by the cores really
  idle** - `top -l 2 -n 0 -s 1`, the idle share of the second sample times the cores, one measurement for 5 s shared by
  every check (without `top`: the cores less the 1-minute load) -, less 1 core for every VM admitted in the last 30 s
  (it boots; a warm pool clone as well, and a second clone of one refill round only when the CPU still admits it), so
  waiting requests are admitted one by one with the effect of the ones just started.
  The warm pool of workgroup VMs
  (speculative starts) needs 1 idle core of that; a work, browser, test or CI VM needs it above the host's
  reserve (about 1–2 cores, or what `CPU_LOAD_MAX_PERCENT` leaves, §1.3) and 1 more core for the start of a session:
  when the CPU is short, work VMs wait first.
  **The VM of a session the hub placed passes no CPU check** (ADR-819 §8,
  `VmManager._take_slot`): the runner reports its CPU use, the hub places by it, and a placed session is not sent
  back because the device finds itself busy; a
  work VM waiting in its queue is held back by the CPU only while another start of that queue boots
  (`Demand.booting`, §3.7).
  Not the load average
  any more (Release 44, 2026-12-02: macOS counts briefly waiting threads of the virtualisation in it - load 38.1 on 36
  cores with 18 % idle - and it lags a minute, so the admission stayed shut for 13 minutes, then let four starts
  through in three seconds); the VM's RAM plus its host share fits into the room
  of §3.4 - the memory the host really has free beyond its base need less the VMs still settling; without a reading also the bounded promise of the VMs of every kind (ADR-364 and its addendum of
  2026-12-15); the disk it needs is free; at most **2 macOS VMs per Mac** (`MACOS_VMS_MAX`, Apple's
  licence, 16 §8.4) - the only fixed number; then the turn (above).
- **Running work is never ended** to make room.
  What gives way: warm pool entries (they stay while the volume of the
  slot homes is away, 13 §6.1, HOT-25), then idle work VMs (§3.7: no job
  or call in progress, and unused for `decisions.idle.workvm_s` or without a working session; stopped with their disk,
  started again on demand) - for a workgroup VM, for a work VM request whose RAM is short before it waits, and every
  minute while the host's really free memory is below its reserve (`WorkVms.pressure_pass`, ADR-364).
- A workgroup VM refused here fails its session with `capacity_exhausted` (`memory`, `disk`, `turn`, `macos` or no room; never `cpu`), the hub
  places the next attempt - here or on another device where it fits - unless the session takes a VM of an older
  golden (§3.3, §3.3.1); a work VM request of a connected runner gives its grant back to the hub (§3.7).
  The start of a session of a task or of a dedicated VM goes back to the hub at its first `capacity_exhausted` (WORK-START, `VmManager` with `central`): the hub places the next attempt by its central order, here or on a device with room, so the device's own wait below would only hold the attempt back.
  Only a start without a task or dedicated VM, where the hub has no order to keep, still waits as follows: a refusal that passes on its own (`PASSING`: `disk`, `turn`; the CPU refuses no
  session's VM) chooses again every 2 s for up to 60 s first
  (`vm.lifecycle.SLOT_WAIT_S`, `runner.vm.slot_wait`), outside the workgroup's lock, so the workgroup's resumes and
  starts on a VM with room go on meanwhile (Release 44, 2026-12-02: a golden build refused three starts for 30 s with
  two-thirds of the RAM free).
  A refusal `disk` by the measured room (`disk_room_mib=`, §3.4) does not pass on its own and is not waited for (`vm.lifecycle.LastingRefusal`): the session fails at once (2026-12-15: a subagent waited 60 s for it and then ended as `failed`).
  The hub places the next attempt of a main session; a refused child session ends `failed`, and a next attempt for it is the follow-up pull request 1310.
  A start refused for capacity names the step and the resource in the `details` of its `session.status` event (`step` `vm`, `capacity`, `cause`; `sessions.failure.vm_details`).
  No host check of a new main session runs before it any more (§3.3, ADR-819 §8).
  Every refusal logs the numbers it was decided with: `runner.vm.slot_refused wg_id= reason= …` -
  `idle_cores= starting_cores= reserve_cores= need_cores= cores= source=` (cpu, a work, browser, test or CI VM only), `disk_free_mib= need_mib=` (disk), `need_mib= room_mib= room_now_mib= used_mib= promised_mib=
  budget_mib= in_flight=` and `ahead_mib=` (turn) or `released_mib=` (memory) -, and the refused placement names the
  reason (`runner.vm.placement … code=capacity_exhausted detail=`).
  A stopped VM of an older golden whose replacement
  was refused for capacity is not restarted against the same refusal (the restart needs the same slot).
  A waiting work,
  browser, test or CI VM logs why it waits when it begins and every 30 s: `runner.workvm admission_wait ticket= kind=
  waited_s= reason=` - `queue` (its turn in the FIFO of a runner without a hub), `slot`, `disk`, or the admission's last refusal of its kind with its
  numbers.
  `agent-runner status` shows per kind the active, the waiting and the longest wait (`status.admission …
  waited_s=`); the metric `agent_runner_admission_wait_seconds{kind}` and the alert `agent-runner-admission-wait`
  (over two minutes, 08-monitoring.md) watch it.
  The guest's control service takes about 1.6 cores per active session
  VM (2026-12-02: 213 threads, 12-16 sessions) - together more than every test run; it counts in the measured idle
  cores like any load (HOT-55 takes it on).
- **Visible**: `agent-runner status` prints `runner.status.admission kind= active= waiting= waited_s=` per kind (from the store:
  the VM rows and the mirror `runner.workvm_wait`, which holds the work queue and the session holds with their kind),
  the metrics `agent_runner_admission_active{kind}` and `agent_runner_admission_waiting{kind}` (08 §3).
- **The VM start queue for the hub** (VM-QUEUE, 08 §4.2): every ticket also names the task the VM is for (a work VM's
  task; for a session the task `ensure_vm` names through `admission.requesting`; none for a login VM), the size it asked
  for (RAM, vCPUs) and the reason of its last refusal - only a reason of `Admission.judge` above (`REASONS`, the one
  list; `disk` also when the measured disk room holds it back, `turn` also while an earlier request goes first in the
  work VM queue).
  A request that waits only for a slot account names no reason: never "no slot" while RAM and CPU are
  free.
  `Admission.report` gives the counts per kind and the oldest 100 tickets with every device sample
  (`vm_queue`).
  A session hold is one per kind and task (formerly one per kind, which named only the first refused
  task and counted one session however many were refused): each refused session keeps its own age and newest reason,
  `started` ends only its own hold, and the report marks it as a hold (`hold`: the hub places the session's next
  attempt, here or on another device, unless the session was placed here meanwhile).
  The RAM kept for waiting requests (`Admission.reserving`: `ahead_mib` and the
  warm pool's `Pool.missing`) counts of the holds of a kind only the oldest - one VM's RAM, as the one hold per kind
  did before - because a refused session's next attempt often starts on another device.

### 3.9 Minimum guest stand, clean-up, figures (HOT-38, ADR-093 addendum HOT-38)

- **Minimum guest stand** `0.3.0` (`vm.guest_stand.MIN_GUEST`, the oldest stand the runner still adapts its answers to;
  every guest from it has the context export).
  The guest version of a VM is that of its golden record (unknown counts
  as below).
  While the newest ready golden reaches the minimum, no session starts or resumes on a VM below it
  (`vm.guest_unsupported`; preferences included): the session gets a running VM with room, a stopped or a new VM of a
  supported guest (§3.3, the room check of HOT-32 applies to them as to every VM).
  A device whose golden is still below
  the minimum is unchanged.
  **Raised with ADR-538 step P3** (§4 of the decision), with the central model relay, the
  first user of the boot key: the minimum also requires the guest change `ADR-538-P3-relay`
  (`vm.guest_stand.MIN_CHANGES`) - a guest with the boot key of `ADR-538-P3-boot-key` that also opens the session grant
  of the central model relay (§10.2a) - so the VMs of an older golden, also those with a boot key but without the
  relay change, are replaced as they become idle once the newest ready golden has it.
- **Clean-up** of unused goldens: §3.1.
- **Figures**: `status` and `doctor` (§1.2) read the store and the Lima home only (allocated blocks of the instance
  directories); no `limactl` call.

### 3.10 Test workgroups: a VM of its own per task (ADR-112)

A session listed with `vm_dedicated: true` (its workgroup is a test workgroup, `03-api.md` §6.1) asks
`ensure_vm(dedicated=<task>)`: a VM of `prefer` made for the same task (its parent's for a subagent - the child start
of §13 carries the mark from the parent's VM -, its own for a resume) whose guest is supported, else a fresh VM of the
newest golden (pool or clone, through the device admission of §3.8 like every workgroup VM; no room check, the VM is
the task's alone) recorded for the task (`runner.vm.dedicated_task_id`).
No other session ever chooses it (the steps of
§3.3 leave it out), the golden switch leaves it alone, and the pool task deletes it (`dedicated_pass`, with the final
checkpoints of a running one) once no session on it lives and it was not used for 5 min.
An older hub never sends the
mark; an older runner ignores it.

## 4. Sandbox (two independent layers, ADR-008)

Each layer alone MUST stop every attack of the attack suite (`07-testing.md`, ATK).
Hooks (§5) are additional
visibility and policy, never the only barrier.

### 4.1 Layer 1 – Claude Code configuration

Command line (inside the Landlock launcher, §4.3):

```
/opt/claude/claude --restricted --strict-mcp-config --mcp-config /opt/agent-guest/mcp.json
  --tools Read,Glob,Grep,Edit,Write
  --disallowedTools Bash,Agent,Task,WebFetch,WebSearch,NotebookEdit,Skill
  --permission-mode dontAsk --disable-slash-commands
  --append-system-prompt-file /run/agent-guest/harness/<session_id>.md
  [--resume <claude_session_id>] [--model <model_id>]
```

The command line carries no prompt (HOT-09): Claude Code connects its MCP servers in the background and runs a turn
from a command-line prompt at once, so that turn would miss the platform tools.
The initial prompt is delivered into
the TUI like a follow-up once the agent listed the platform tools (step 6).

`/opt/agent-guest/mcp.json`:
`{"mcpServers":{"platform":{"type":"http","url":"http://127.0.0.1:7700/mcp","headers":{"Authorization":"Bearer ${PLATFORM_SESSION_TOKEN}"}}}}`.

### 4.2 Managed settings (`/etc/claude-code/managed-settings.json`, root 0644, generated at golden build by `agent_guest.sandbox.settings`)

- `permissions.defaultMode: "dontAsk"`, `permissions.disableBypassPermissionsMode: "disable"`,
  `disableAutoMode: "disable"`.
- `permissions.allow`: `Read`, `Glob`, `Grep`, `Edit`, `Write`, and every platform tool
  `mcp__platform__<tool>` of `03-api.md` §8.1.
- `permissions.deny` tools: `Bash`, `PowerShell`, `Agent`, `Task`, `TaskOutput`, `TaskStop`, `KillShell`,
  `BashOutput`, `Monitor`, `WebFetch`, `WebSearch`, `NotebookEdit`, `Skill`, `Workflow`, `CronCreate`,
  `CronDelete`, `RemoteTrigger`, `EnterWorktree`, `ExitWorktree`, `SendMessage`, `TeamCreate`, `LSP`.
- `Edit(…)` denies (cover all write tools; `Write(path)` rules are ignored by Claude Code 2.1.330):
  `~/.claude/**`, `~/.claude.json`, `**/.claude/**`, `**/.mcp.json`, `**/CLAUDE.md`, `**/.git/**`, `**/.gitconfig`,
  `//etc/**`, `//opt/**`, `//usr/**`, `//var/**`, `//proc/**`, `//run/**`, `//srv/sessions/*/home/**`.
- `Read(…)` denies: `//etc/agent-guest/**`, `//var/lib/agent-guest/**`, `//proc/**`, `//run/agent-guest/**`
  except the own harness file (denied paths are absolute; the own harness is outside these via the
  launcher's read rule – Claude reads it at start before tools run), `//srv/sessions/*/home/**`.
- `allowManagedPermissionRulesOnly: true`, `allowManagedHooksOnly: true`, `allowManagedMcpServersOnly: true`,
  `allowedMcpServers: [{"serverName":"platform"}]`, `strictKnownMarketplaces: []`,
  `disableSkillShellExecution: true`.
- Hooks: one HTTP hook per event of §5.1 → `http://127.0.0.1:7700/hooks/<Event>`, `timeout: 15`, header
  `Authorization: Bearer $PLATFORM_SESSION_TOKEN`, `allowedEnvVars: ["PLATFORM_SESSION_TOKEN"]`; tool events with
  `matcher: "*"`.
  `allowedHttpHookUrls: ["http://127.0.0.1:7700/hooks/*"]`,
  `httpHookAllowedEnvVars: ["PLATFORM_SESSION_TOKEN"]`.
- `env`: `DISABLE_AUTOUPDATER=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`,
  `DISABLE_ERROR_REPORTING=1`, `CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1`.
- No command hooks, no stdio MCP servers, no command status line (each would need an exec exception).

### 4.3 Layer 2 – operating system

Per session (created by `agent-guest-control`):
- User `s-<30 hex of session id>` (all hex digits without the UUID version and variant digits 13 and 17; GST-05
  decision 18), UID from 20000–29999 (lowest free), group of its own, shell
  `/usr/sbin/nologin`, no home creation by `useradd`.
  Directories `/srv/sessions/<session_id>/{work,home,home/.claude}`
  owner session user, 0700; `work` is the workspace; `.claude.json` pre-seeded (onboarding done, trust for
  `work`).
  ACL `u:root` implicit; the control process reads the transcript as root.
- **The shown session directory** (ADR-072 amendment of 2027-01-02, pull request #5841; `agent_guest/shown.py`).
  A session created from a context archive sees its session directory under the ID of the session its conversation's paths come from, the root of the conversation, and a chain of restores keeps that one ID.
  The directory on disk stays `/srv/sessions/<session_id>`; the root is recorded in the root-only file `conversation-root` of that directory.
  In the properties below `…` is then `/srv/sessions/<root>`: `WorkingDirectory`, `HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and the launcher's `--session-dir` and `--rw` paths name it, and the directory on disk is bound in under both names (`BindPaths=/srv/sessions/<id> /srv/sessions/<id>:/srv/sessions/<root>`).
  Every read-only bind below the session directory (the second program's configuration, model catalog and protected names, the third program's settings, the terminal client's configuration) is made under both names, so neither name opens a path the other one protects.
  The user, the unit name, the harness file and the token stay those of the session itself.
  A session that was not restored, or whose archive names no session directory of this guest, is shown under its own ID and its unit is unchanged.
  A path the session's program hands to the control process (PreToolUse input and the targets of the symlinks on its way, `file.changed`, `capture.file_written`) is mapped from the shown name to the directory on disk before any rule judges it; a path that is not mapped lies outside the session's directory and is refused.
  The PreToolUse policy walks a path as the unit's mounts show it: where a path, a link target or a climb with `..` reaches the shown session directory, it goes on in the directory on disk, so nothing in the directory of the session that name belongs to takes part in a decision.
  An absolute path below the session directory is in a journal record the one the session's program names, the shown one: the records of its tools hold the program's own text, and the record's session ID says whose directory it is.
  The path of a PreToolUse decision (`session.hook`) is judged on disk and mapped back before it is journaled; a refused path outside the session directory is recorded as resolved; paths relative to the workspace (`session.file`) are the same under both names.
- Harness file `/run/agent-guest/harness/<session_id>.md`, owner root, 0444 (directory 0711).
- Session token: 32 random bytes b64u, generated by control, only its SHA-256 stored; given to the unit as env.
- Transient unit `agent-session-<session_id>` started by `systemd-run --pty --unit=… --collect` inside the tmux
  window (§7) with properties:

- Group: Identity
  - Properties: `User=`/`Group=` session user, `WorkingDirectory=…/work`, `UMask=0077`
- Group: Environment
  - Properties: exactly the allow-listed env of §10.3 (+ `HOME`, `CLAUDE_CONFIG_DIR=…/home/.claude`, `PLATFORM_SESSION_TOKEN`, `TERM=xterm-256color`, `LANG=C.UTF-8`, `PATH=/usr/bin:/bin`)
- Group: Filesystem
  - Properties: `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateDevices=yes`, `PrivateTmp=no` + `TemporaryFileSystem=/tmp:rw,noexec,nosuid,nodev,mode=1777,size=512M`, `TemporaryFileSystem=/srv/sessions` + `BindPaths=/srv/sessions/<id>`, `TemporaryFileSystem=/run/agent-guest/harness` + `BindReadOnlyPaths=/run/agent-guest/harness/<id>.md`,
    `InaccessiblePaths=/etc/agent-guest -/var/lib/agent-guest -/run/agent-guest/control.sock -/run/agent-guest/api.sock`, and `InaccessiblePaths=-/run/dbus/system_bus_socket -/run/systemd/private -/run/systemd/transient` (the system bus, systemd's private socket and the transient unit files expose every unit's environment, i.e. other sessions' tokens; Landlock cannot refuse a UNIX connect;
    SBX-02 decision 24)
- Group: Kernel/processes
  - Properties: `ProtectProc=invisible`, `ProcSubset=pid`, `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectKernelLogs=yes`, `ProtectControlGroups=yes`, `ProtectClock=yes`, `ProtectHostname=yes`, `RestrictNamespaces=yes`, `RestrictSUIDSGID=yes`, `LockPersonality=yes`, `RestrictRealtime=yes`, `PrivateIPC=yes`, `KeyringMode=private`, `CapabilityBoundingSet=`,
    `SystemCallArchitectures=native`
- Group: Syscalls
  - Properties: `SystemCallFilter=@system-service landlock_create_ruleset landlock_add_rule landlock_restrict_self`, `SystemCallFilter=~@privileged @mount @debug @module @reboot @swap @obsolete @cpu-emulation`, `SystemCallFilter=~bind:EPERM listen:EPERM io_uring_setup:EPERM io_uring_enter:EPERM io_uring_register:EPERM` (no socket name another session could reach, ADR-064 §4;
    the launcher also refuses `setsockopt(SOL_SOCKET, SO_PASSCRED/SO_PASSPIDFD)` by seccomp)
- Group: Network
  - Properties: `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `IPAddressDeny=any`, `IPAddressAllow=localhost`
- Group: Exec
  - Properties: `NoExecPaths=/`, `ExecPaths=/opt/claude/claude <python3 realpath> <lib-dynload dir> <exec_paths from build.json>`
- Group: Resources
  - Properties: main sessions: `MemoryMax=4G`, `MemorySwapMax=512M` (a hard bound with zram in the VM, ADR-364 addendum 1), `CPUQuota=200%`, `TasksMax=256`, `IOAccounting=yes`, `RuntimeMaxSec=8h`; subagent sessions: same with `RuntimeMaxSec=30min`
  - Exception (ADR-320 section 4, owner decision of 2026-12-19): the main session the hub marks `orchestrator_kept` -
    the user's hosted orchestrator - gets `RuntimeMaxSec=infinity`: elapsed time never ends it, before or after its
    pairing, after a reload, a resume or a move to another VM.
    The runner sends `limits.runtime_unbounded: true` only for such a session and only to a guest with the change
    `ORCHESTRATOR-LIFETIME` (`agent_runner.sessions.lifetime`); `runtime_max_sec` (8 h) still bounds a turn of the piped Codex.
    The idle suspend leaves such a session alone as well, also before its pairing.
    Every other session, an older guest and a session the hub lists without the mark keep the limits above; stops,
    revocations, pauses and the other bounds are unchanged.
  - The bound counts from the unit's start; every suspend and resume starts a new unit.
    The hub orders `rest_at_limit` for every main session with a lifetime (device state, task 01a29fc0), and the runner passes it to a guest with the change `RUNTIME-LIMIT-RESTS` as `limits.rest_at_limit` (`agent_runner.sessions.lifetime`).
    When `RuntimeMaxSec` ends the unit of such a session while it rests between turns (`idle`), the guest ends it `suspended`, as after the idle suspend, and not `failed` (`agent_guest.sessions.rests_at_limit`).
    Its subagents and VMs stay, and its next wake resumes it in a new unit; within a turn, or without the order, it fails `agent_exited` as before.

- Landlock launcher `agent_guest/sandbox/landlock.py` (stdlib `ctypes`, run as
  `python3 -I /opt/agent-guest/agent_guest/sandbox/landlock.py <args> -- /opt/claude/claude …`): requires ABI ≥ 4
  (else exit 126, session `failed` reason `sandbox_failed`); handles all filesystem access bits of the ABI
  and `NET_BIND_TCP|NET_CONNECT_TCP`; rules: read-only `/usr`, `/lib`, `/etc`, `/opt/claude`, `/opt/agent-guest`
  (read only, for mcp.json), `/proc`, `/sys/devices/system/cpu`, the harness file; read-write
  `/srv/sessions/<id>` and `/tmp`; devices `/dev/null`, `/dev/zero`, `/dev/urandom`, `/dev/random`, `/dev/tty`,
  `/dev/pts`, `/dev/ptmx` (`READ_FILE|WRITE_FILE|IOCTL_DEV` where ABI ≥ 5); `EXECUTE|READ_FILE` only on
  `/opt/claude/claude` and its ELF interpreter; `NET_CONNECT_TCP` only port 7700; no bind.
  Then
  `prctl(PR_SET_NO_NEW_PRIVS)`, `landlock_restrict_self`, `execv`.
  After `execv` the Python interpreter can no
  longer be executed (no EXECUTE right).
- nftables (`/etc/nftables.d/agent-sessions.nft`, loaded at boot):
  ```
  table inet agent_sessions { chain out { type filter hook output priority 0; policy accept;
    meta skuid 20000-29999 oif lo tcp dport 7700 accept
    meta skuid 20000-29999 ct state established,related accept
    meta skuid 20000-29999 counter drop
    meta skuid "platform" tcp dport 443 accept
    meta skuid "platform" udp dport 53 accept
    meta skuid "platform" tcp dport 53 accept
    meta skuid "platform" oif lo accept
    meta skuid "platform" ct state established,related accept
    meta skuid "platform" counter drop } }
  ```
  In `TEST_MODE` golden variants the `platform` rule additionally allows the host gateway port of the model double.
  Dropped packets are counted (metric `agent_runner_session_egress_denied_total` via guest metrics).

### 4.4 Isolation between sessions of one VM

Different UIDs, 0700 directories, `TemporaryFileSystem=/srv/sessions` + own bind (other sessions invisible),
`ProtectProc=invisible`, separate cgroups with limits, one token per session; the API process maps the token to
exactly one session and serves only that session's data.

Context checkpoints (ADR-072 §§2, 7; `agent_guest/contexts.py`; review KOR-33): the export reads only the
conversation's own files below `home/.claude` (`projects/<cwd key>/<id>.jsonl`, its companion directory,
`todos/<id>*`; every `.jsonl` cut after its last line feed; never Claude Code's `file-history/<id>/`, ADR-072 addendum
2026-12-08, which the runner also leaves out of an older guest's archive), as root with `O_NOFOLLOW` and only files
of the session user; it never exports settings, `.claude.json`, commands, agents, skills or credentials, and never the
workspace: the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12).
A checkpoint holds no picture
either (owner decision of 2026-12-12, ADR-072 addendum "a checkpoint holds no picture"): with the hub's rule of the
order (`exclude`) every picture in a conversation line is replaced by the text `[image not stored: the hub stores no
pictures]` with the JSON kept valid - by the guest, or for a guest without `CHECKPOINT-EXCLUDE` by the runner
(`gitpart.strip`).
With the request's `trees` (the
blobs of the newest commit of each repository directory, change `CONTEXT-NO-WORKSPACE`) the guest reads every regular
file of the workspace once, hashes it as a git blob and writes only paths and counts of what git does not hold into
`context.json` (`workspace: "none"`, `unsaved {changed, deleted, outside, unread, paths}`, at most 50 paths); a link
counts like a file whose content is its target (git keeps it that way), and an entry the walk cannot read (a special
file, a file of another owner, an unreadable file or directory) is `unread` with its path; only protected names (`.git`,
`.claude`, `CLAUDE.md`, `AGENTS.md`, ...), which no session writes, are not counted.
A tree also names its `executable` files (change `CONTEXT-TREE-MODES`, ADR-4681 section 8) where the runner knows that
the directory held git's modes (`runner.git_tree.executable`): a tracked file with another execute bit, or a link in its
place, then counts as changed.
A guest with the change `CONTEXT-MODE-BITS` gets them as `executable_bits`, one bit per path of the tree in code point order, because the paths by name can double the request.
Without them only contents are compared, and the runner takes a clean workspace as no answer for the session's rest.
When the request body with these bits exceeds `TREE_REQUEST_BYTES`, the runner sends the names instead where they fit; it never leaves known modes out to make a request fit, since a changed mode would then count as saved.
A runner that
sends no `trees` gets `workspace: "omitted_too_large"`; it sends none when it is a runner before
`CONTEXT-NO-WORKSPACE`, when the session has more than `TREE_DIRS_MAX` repository directories or more than
`TREE_FILES_MAX` paths in all, when the request body would exceed `TREE_REQUEST_BYTES` with the modes in each form the guest takes, when the tree of a
repository's commit is unknown to it (`gittree.record_unknown`), and when it asks again
without them after the guest refused the request with them as too large (`413 size_exceeded`) - the one list of these
causes is `workspace_incomplete` in §3.6.
The guest answers it with zero counts and no `unsaved`: not counted, never the complete `empty`.
The stage and the restore still take the `work/` of a checkpoint sealed
before (execute bits, empty directories, links inside it).
A staged context lives in
`/srv/sessions/.contexts/<id>` (root 0700, hidden from sessions by `TemporaryFileSystem=/srv/sessions`, removed
after 6 h unused); the stage accepts only the files of the conversation named in `context.json`, does not parse
transcript lines (integrity comes from the runner's AEAD, digest and signed manifest), and writes the transcript baseline.
The conversation keeps its paths (ADR-072 amendment of 2027-01-02, pull request #5841): a new sandbox is shown to its program under the session directory the archive's `cwd` names (§4.3), so the stage leaves those paths of the transcript as they are and records that session ID for the restore.
The archived session's own directory, which a session that was itself restored can have in its transcript beside the shown one (§4.3), is replaced by the shown one: the next unit does not bind it.
The byte rewrite of before remains for two cases, once, at the stage: a sandbox that already exists keeps the directory it is shown under, and an archive whose `cwd` is not `/srv/sessions/<uuid>/work` names no session directory of this guest.
There the stage replaces the old session directory and cwd key byte for byte with those the program will name, in the transcript files and names (entries are never filtered or reordered).
`context.json` `cwd` of an export is the work directory as the session's program names it, so the checkpoint of a restored session names the root's, and the conversation lies under that key.
A staging whose record names another directory than an existing sandbox is shown under is `409 state_conflict` at the create and is discarded; the next stage is written for the sandbox as it is.
The restore in `POST /v1/sessions` only moves the staged
files into the sandbox - replacing those of a `suspended` session of the same ID - before `sandbox_ready`, hands
everything to the session user (without following links) and starts `claude --resume <id>` (same conversation ID,
the same file is continued).
The workspace scanner starts afterwards and takes the restored tree as its baseline;
the transcript follower skips the records of the restored transcript (`transcript-baseline.json`), so a restore
posts neither `session.file` nor earlier turns again.
Before an export reads anything, the conversation file must be
quiet: the export waits (polling every 0.1 s, at most 20 s) until the file was not written for 1 s and - for an
`idle` session - until its last conversation record is a final assistant answer (no `tool_use` block); `working` and
starting sessions are exported at once.
A conversation that then holds no complete turn (no `user` and no
`assistant` record) is `409 state_conflict`: there is nothing to save yet (KOR-33 E2E: the `Stop` hook reports
`idle` before Claude Code has written the turn; such checkpoints held only a few hundred bytes and their restore
failed the agent's start).
An export with `trees` that is refused for its conversation (`409 state_conflict`, or `413 size_exceeded` over the
transcript limit) counts the workspace all the same and names it as `detail.cause`: `workspace_clean` when git holds
every file or there is none, else `workspace_unsaved`; none when it could not be counted (ADR-4681 section 8).

### 4.5 Sandbox self-test

`agent_guest.sandbox.selftest` runs at golden build, when a pool VM is filled (before it is marked ready) and when the
guest version changes – never on the hot path: starts a probe (Python; the outer launcher layer additionally
allows executing the interpreter, the probe then applies the session's own ruleset as a second layer, so its
effective rights equal a session's – Landlock layers can only restrict) in an identical unit and asserts: `/bin/sh`, `git`,
`python3` exec → EACCES; `ld.so <file>` → mapping fails; write outside workspace → EROFS/EACCES; other session dir
invisible; TCP to 1.1.1.1:443 and to 127.0.0.1:8787 refused; DNS fails; port 7700 reachable; `unshare` → EPERM.
Failure ⇒ guest health `state:"broken"`, VM never assigned.

### 4.6 Spike defects that MUST be fixed

1. Session token compared with `hmac.compare_digest` against the stored SHA-256; session table cached in memory,
   updated via control (no file re-read per request).
2. Path policy resolves paths with `os.path.realpath` (symlinks), after joining relative paths to the workspace;
   a path whose resolution leaves the workspace (writes) or workspace ∪ own harness (reads) is denied; paths that
   do not exist are resolved through their deepest existing parent.
3. MCP and operation parameters are validated against the JSON Schemas (`additionalProperties:false`,
   `bool` is never accepted as integer).
4. Hashes over structured data use canonical JSON (`04-crypto.md` §1).
5. Asciicast offsets are monotonic across recorder restarts (offset continues from the last written offset;
   a restart writes an `"m"` marker event, not a new header).
6. Terminal bytes decoded with an incremental UTF-8 decoder (`codecs.getincrementaldecoder("utf-8")(errors="replace")`).
7. Prompt hashes are registered only through `POST /v1/sessions/{id}/prompts` (control API), never by direct DB
   writes.

## 5. Guest agent and hooks

### 5.1 Processes (least privilege, stdlib only)

- Service: `agent-guest-control`
  - User: root
  - Listens: `/run/agent-guest/control.sock` (root:`agent-ctl`, 0660) and `/run/agent-guest/api.sock` (root:`platform`, 0660)
  - Duties: control protocol `03-api.md` §7; session users, directories, units; tmux server on `/run/agent-guest/tmux.sock` (root 0600); recorder; transcript reader; file import/export; context export, staging and restore (ADR-072, `contexts.py`); workspace scanner; journal owner (SQLite); pending MCP calls; pings; metrics (cgroup files); the boot key (below)
- Service: `agent-guest-api`
  - User: `platform` (system user, no login)
  - Listens: `127.0.0.1:7700`
  - Duties: `/mcp`, `/hooks/<Event>`, `/model/…`; forwards journal records and pending calls to control over `api.sock` (JSON lines request/response); the API process may journal only `session.hook`, `usage`, `ping.delivered`, `guest.error` and `platform.refused`, every other kind is written by control (KOR-07)

**Boot key** ([ADR-538](../adr/538-a-runner-is-only-hardware.md) §3, step P3; `04-crypto.md` §4.15b).
The control
process draws an X25519 key pair at each of its starts (`agent_guest.bootkey`) and keeps the private key in its
memory only; it names the public key in every answer of `POST /v1/sessions` (`boot_key`, `03-api.md` §7.1) and opens
items sealed to it.
This is the one exception to "stdlib only" ([key model](../key-model.md) KM-37): the module
`bootkey.py` imports pyca `cryptography` inside its functions, and only the control process imports that module.
The
golden unpacks the wheels the agent tool already pins in `images/versions.json` (`cryptography`, `cffi`, `pycparser`)
once more into `/opt/agent-guest/crypto` (`AGENT_GUEST_CRYPTO_LIB`), owned by root with no access for group or others:
the guest agent has no system account besides root (its control process) and `platform` (its API process), and of
the two only root needs the library, so neither `platform` nor `agent-orch` nor a session account can import it from
there or read it; the build fails when the key cannot be made with exactly that copy or when one of these accounts
reaches the directory (`images/provision/install.sh`).
A control process that cannot load the library from exactly
that directory does not start (`agent-guest-control: bootkey_unavailable <path>`) - also when the interpreter finds
another copy elsewhere, for example a system package: the loaded library must be the file at
`<path>/cryptography/__init__.py`.
A restart of the control process draws a new key: the public key
a running session's start reported is then stale until the session's next start or resume names the new one.
Nothing
is sealed to the boot key yet; the central model relay (ADR-538 §3) is its first user.

Group `agent-ctl` contains the Lima default user (so Lima's socket forwarder can connect) and nobody else.
Both services: `Restart=always`, `NoNewPrivileges=yes`, `OOMScoreAdjust=-900` (when the whole VM runs out of memory
the kernel ends a session's process, not the path every session's hooks and tools take) with a bound of their own,
`MemoryMax=2G` for control and `1G` for api, so the protection never turns a growth of these services into kills of
sessions (both hold about 50 MB on a fresh VM, the alert `agent-runner-guest-memory-high` fires above 300 MB; a kill at
the bound stops the whole unit, `OOMPolicy=stop`, and `Restart=always` starts it again while the sessions' calls wait
for it).
The tmux server runs in a scope of its own (`tmux.py`), so the sessions survive that restart; it inherits
`-900` from the control process without a bound of its own - its panes keep tmux's default 2000 lines each; api
additionally
`ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, no write paths.
Hook and MCP handlers time out after 10 s
internally (below the 15 s hook timeout).
A request over `api.sock` that finds the control process away (its socket
missing or refusing, or a new connection broken before the request left: it is starting again) waits for it, every
0.25 s, at most 10 s and never longer than its own time limit (`apisock.RECONNECT_SECONDS`); nothing was sent, so this
holds for every op.
A `pending.wait` whose connection ended after it was sent is asked again for the rest of its time
(it only reads; the pending call is in the journal).
A `final` wait - the tool's only wait for a read or work VM call - ends a call still unanswered only at its own time limit, with `guest.error pending_unanswered`.
So a control process that is back within that wait (a restart:
about one to three seconds) ends no session through a failed hook (`hook_unavailable`) and fails no platform tool
with "The platform is not reachable right now" (2026-12-04).
A `prompt.check` that was never sent because the control
process stayed away longer (the client marks it `apisock.NOT_SENT`) accepted nothing: Claude Code has its `block` and
the session goes on, like a refusal; an `unavailable` the control process answered itself may come after the
acceptance was committed and still ends the session.
A turn's end tries its calls again (`hooks._again`,
`TURN_RETRY_SECONDS`) and waits no further after an attempt that found the control process away (`NOT_SENT`) once its
attempts and waits took `TURN_RETRY_BUDGET_SECONDS`, since each such attempt may itself wait for it; a control process
that is there but slow (`SENT`) keeps every wait (HOT-51 stage 2).
A `pending.wait` whose connection broke when its
time was over is no answer in time (the tool's `timeout`), not "not reachable".
The change is a guest version of its
own (`contract_changes/GUEST-OUTAGE.json`, no contract part), so the runner builds the golden image that carries it.

### 5.2 Hook events

The 18 events: `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`,
`PostToolUseFailure`, `PermissionRequest`, `PermissionDenied`, `Notification`, `Stop`, `StopFailure`,
`SubagentStart`, `SubagentStop`, `PreCompact`, `PostCompact`, `ConfigChange`, `InstructionsLoaded`, `CwdChanged`.
Every call is journaled as `session.hook` (`03-api.md` §7.2), except the routine ones: `PreToolUse` `allow` and
`PostToolUse` `none` (without a reason) are counted per session in the journal of control and written as one
`session.hook` summary `{event:"summary", decision:"allow", counts, tools, from, to}` at most every 10 s, before any
other hook or state record of the session and by a one-second ticker (ADR-086 §3, `agent_guest/hook_summary.py`,
setting `limits.HookLimits`; 0 turns it off).
Denies, blocks, faults, `UserPromptSubmit`, `Stop` and every other
event stay single records in their place.
`SessionStart` is not delivered over HTTP in
2.1.330; the session start is journaled by control when the unit starts.
`SubagentStart` must never occur (tools
denied); if it does it is journaled with `decision:"none"` and raises `guest.error subagent_hook_seen`.

### 5.3 PreToolUse policy (deterministic, `agent_guest/policy.py`)

Evaluated in order; first match decides:
1. Tool `mcp__platform__<t>` with `<t>` in the tool list of `03-api.md` §8.1 → allow.
2. Tool `AskUserQuestion` of a main session → deny with the sentence `question_needs_reason` of
   `contracts/mcp/hook-deny-reasons.json`, whatever the session's start held; no operation is requested, because a
   session asks no question (ADR-2911, guest change `OPEN-STEPS`).
   Any other tool not in {`Read`,`Glob`,`Grep`,`Edit`,`Write`} → deny "Tool <name> is forbidden in agent.dfx.swiss sessions.
   Request actions through the platform tools (mcp__platform__request_operation)."
3. `Glob.pattern` / `Grep.glob`: deny if it starts with `/` or `~`, contains a `..` segment, or contains a NUL.
4. Path = `file_path` or `path` (default: workspace); relative paths joined to the workspace; resolved per
   §4.6.2.
5. `Write`/`Edit`: path must lie inside the workspace and not match a protected pattern (`*/.claude/*`,
   `*/.claude.json`, `*/.mcp.json`, `*/CLAUDE.md`, `*/.git/*`, `*/.gitconfig`) → else deny.
6. `Read`/`Glob`/`Grep`: path inside the workspace or equal to the own harness file → else deny.
7. Allow.

Deny reasons are fixed English sentences (contract fixtures).
Every deny: journal `session.hook` with path (as the program names it, §4.3), hub
audit item `hook.denied` (session, tool name, rule number – never the path), metric counter.

### 5.4 UserPromptSubmit (prompt origin)

`normalise(text)`: if the whole prompt matches `^<pasted_content id="[^"]*">\n(.*)\n</pasted_content id="[^"]*">$`
(DOTALL) take the inner text; strip surrounding whitespace; NFC.
A row (`session_id`,
`sha256_hex(normalise(text))`) in `prompt_registry` with `used_at` NULL is accepted and marked used.
Any other
text is text typed into the pane, which KONZEPT E-52 allows: it is accepted under a fresh `prompt_id` that names no
prompt (`prompt_accepted`, no sender line; the turn's acting user, for the audit only, is the one person attached to
write, `terminal.attached.writer`, and the turn is marked typed, `turn_typed`; ADR-636).
Only while the guest's own
delivery writes a registered prompt into that pane (§6, `Delivery.writing`), for the text of a prompt whose delivery
was refused less than `WITHDRAWN_SECONDS` (600 s) ago (`Delivery.withdrawn`: a late hook must not run that failed
prompt as a turn), and for an unreadable hook body or after `answer_by`, it is blocked (`03-api.md` §8.2), journaled `session.state prompt_refused` and audited
`session.prompt_refused`.
An accepted row's `speaker` (the sender line the runner registered with it, ADR-083 §1) is returned by `prompt.check`
in the same transaction and becomes the first part of `additionalContext` of the answer (addon texts follow after a
blank line); it is part of the decision, not an addon.
A row without it gets no line.

### 5.5 Other hook handling

- `PostToolUse` for `Write`/`Edit`: journal `session.file` (path, sha256 of the new content read by control, size;
  no patch, no content) at once and `session.tool` (the path and the line counts of the written text, never the
  text); the file hint of the same call is checked by control within 5 s without waiting for a walk of the workspace
  (§6.4).
  Owner decision of 2026-12-12 (ADR-025 addendum): the hub stores no copy of code or file contents, git does.
  `agent_guest.contentfree` is the one definition of what a `session.tool` and a `session.file` record may carry
  (03-api.md §7.2); the guest's journal applies it to every such record it writes, and the runner applies it again
  to every such record before it seals the event (§6.4, "Runner"), so a record of an older guest image that still carries
  content loses it before it leaves the device and the session goes on.
  The runner marks such an event with the
  header `ref` `content-free:1`; the hub refuses the kinds without it (`409 client_outdated`, 03-api.md §10).
- `Stop`: main session → state `idle`; subagent session → completion (§13).
  `StopFailure` → `session.status`
  with error.
- `PermissionRequest`, `PermissionDenied`: journal only (mode `dontAsk` never asks).
- Fail closed (ADR-064, KOR-40; replaces the former fail-open): Claude Code itself goes on when a hook request fails
  (500/timeout), so the guest closes the path around it.
  The gateway forwards a `/v1/messages` request with tools
  (or `tool_choice`, `mcp_servers`) only during a turn the `UserPromptSubmit` hook confirmed (session `working`),
  else `403` and `guest.error turn_unconfirmed` - except in the session's compaction window, between the `PreCompact`
  and the `PostCompact` hook (ADR-064 section 1a), where such a request without `mcp_servers` goes out with
  `tool_choice` `none` (OpenRouter: also `provider.require_parameters`) and its answer is passed on only without a
  tool call (else `502`, fail closed).
  A provider answer that the prompt is too long is the fact `guest.error
  context_overflow`, and the `usage` of the first accepted request of the agent's own loop after it (and after the
  start of the API process) carries `context_answered`; the runner carries them, the compaction hooks and the turn ends
  as the audit `session.context_fact`,
  and the hub ends a session whose conversation stays too long (`agent_hub.sessions.overflow`).
  The same two facts come from the second program's gateway route (`relay_gateway._journal`): the refusal is read by the provider's error code from the event that ends a stream or from an error answer, and only a request that offers tools counts as one of the agent's own loop, not the program's summary request.
  A conversation a person shortens in the second program's terminal is journaled as `PreCompact` and, once finished, `PostCompact`.
  A failed decision hook (`UserPromptSubmit`, `PreToolUse`, `Stop`,
  `StopFailure`: fault, failed control call, exception, answer later than the hook timeout) ends the session with
  `failed hook_unavailable` - except a `UserPromptSubmit` whose check never reached the control process (§5.1:
  `apisock.NOT_SENT`, nothing accepted, Claude Code has its `block`) and a `PreToolUse`, which gets its `deny`.
  Layer 1 denies and the layer 2 sandbox remain; the attack suite proves layer 2 alone
  with the switch `open` and the production reaction with `500` (ATK-38 `outage`).
  Hook failures are counted
  (`agent_runner_session_hook_errors_total`).
- Pings: see §9; the `additionalContext` text is exactly the one of `03-api.md` §8.2.
- Session notice (KOR-33, addon `hook_addons/notice.py`): after a resume or restore the first `PreToolUse`,
  `PostToolUse` or accepted `UserPromptSubmit` answer (normally the resumed prompt itself) carries the pending
  notice of §8 once as `additionalContext` (`contracts/mcp/objects.json#/$defs/session_notice`; session rules that
  changed follow in the next of these answers, ADR-3132), before a ping
  notice (joined by a blank line); what is over its 5 000 characters goes with the next such answers.
  Claude Code 2.1.330 sends no `SessionStart` hook (ADR-029), so the first decorated
  answer is the earliest point.
- Draft pull request before the code (contracts/changes/DRAFT-PR.md, addon `hook_addons/draft_pr.py`,
  `agent_guest.draftpr`): a `PostToolUse` of `Write`, `Edit`, `MultiEdit` or `NotebookEdit` below
  `repos/<owner>/<name>/` of the workspace or of `workvm_sync` `from_vm` or `from_run` of a directory at or below it, or a
  `github.commit` with a change the tool `request_operation` saw
  accepted (`succeeded`/`duplicate` with `files_changed` above 0, `pending` without `allow_empty`), is a change of that
  repository; the empty initial commit, a refused, denied or failed commit and a push are not.
  The first change of a
  repository for which no pull request of the session's task is known to the guest (a repository the start's
  `pull_repos` named - the hub's open core pull requests of the task, guest change `PULL-REPOS`, added by
  `agent_guest.draftpr.seed` when the guest accepts a create or a resume - or a `github.create_pull_request` of
  the task that `succeeded` or was a `duplicate`, recorded per task in `guest_meta`; the branch does not matter) gets
  the journal record `session.pr_missing {since, at}` once per task and repository, and a main session gets the
  instruction to open the draft now - in the same hook answer, for a commit in the answer of that
  `request_operation` call - as a session notice (`agent.dfx.swiss session notice: `) before the other notices.
  A
  subagent (`depth` above 0) is never told: it works for its main session, which opens the task's draft; its change
  is journaled as above and settles the repository only for that subagent, so a main session of the task is still
  told on its own first change.
  Later changes, reads and files
  outside a checkout say nothing and cost no database write (a path outside a checkout and a repository already
  settled are decided in memory; other `request_operation` calls ask nothing).
  The runner turns the record into the
  outbox audit `session.pr_missing {since}`; the hub names `task_row.no_pr_at` (that time plus ten minutes) while the
  task is open and has no linked pull request that is open or merged, and the task list shows "No PR" from then on.

### 5.6 Operator profiles (py-spy, ADR-465)

A platform operator takes a profile of a platform process without a shell in the VM or on the device:
`agent-platform device profile` sends the device request `process.profile` (E2E sealed like every device request).

- **Who.**
  The runner serves only a request the user signed itself (not one of the user's agents, so no session and
  no hosted orchestrator) of a user with the platform role `operator` in the verified platform log; anyone else gets
  `failed` `forbidden`.
  The guest serves the capture only on the control socket (root:`agent-ctl` 0660, control
  token, `POST /v1/profile`); `api.sock` and the API port have no such route or op, nftables and the peer checks
  are unchanged.
- **Targets.**
  `control` (`agent_guest.control`) or `server` (`agent_guest.server`, the main PID of
  `agent-guest-api.service`) of a running VM of the device, named by VM ID or Lima instance name; or `runner` (the
  device's `agent_runner run` with its children).
  Work VMs (`wvm-…`) run neither guest process; they have no target.
- **Modes.**
  `record` samples for `seconds` (1-300, default 30) at `rate` per second (1-1000, default 100) with the
  flags `threads`, `gil`, `idle`, `native`, `subprocesses` and gives speedscope JSON; `dump` takes all thread stacks
  once (`native`, `subprocesses`).
  The command line also writes an SVG flame graph and lists the 15 frames of most
  self time.
- **Never local variables.**
  No option reaches py-spy's `--locals`: `agent_guest.profiler` builds every command
  line and refuses one that names it before anything runs; the wrapper on the device has no way to pass it either.
  A profile holds function names, file names and line numbers only.
- **The target runs on.** py-spy runs `--nonblocking` (it reads the target's memory without stopping it).
  The one
  exception is `native`: py-spy unwinds native stacks only by pausing each sampled thread for the moment of its
  sample and refuses `--native` with `--nonblocking`, so a native capture pauses the target that briefly per sample;
  where py-spy has no native unwinding (macOS, some architectures) it is `failed`.
  At most one capture per process
  at a time: the slot of a request is its `vm` and `target` (§11.1), so captures of different processes run side by
  side, a newer request for the same process replaces the older request, and a capture already running in the
  guest refuses the newer one (`busy`, guest `409 state_conflict`) until it ends. py-spy is killed after the
  duration plus 30 s. The output is bounded: 64 MiB before compression, and at most 3.75 MiB of gzip (24 chunks of
  160 KiB) in the answer, because the command line reads every response in one hub answer of at most 8 MiB and a
  sealed full chunk is about 291 000 characters; a larger profile is `too_large` before it is sent.
  Checking and
  compressing run in a worker thread of the runner, never on its event loop.
- **No sudo in the VM.**
  The capture of a guest process runs in the guest's control process itself (root, the
  control socket and its token); it does not use the Lima default user's sudo, so it works the same on a device
  with the operator's root (`guest_operator_root` true) and on one without it, which has no sudo rule for py-spy either
  (ADR-465 addendum).
- **Pinned binaries.**
  The guest image installs the binary of the pinned py-spy wheel (`images/versions.json`
  `py_spy*`, sha256) to `/opt/agent-guest/bin/py-spy` (root, 0700).
  On a platform device `agent-runner service install
  --profile platform` (root) installs the pinned macOS wheel's binary, the root-owned wrapper
  `/usr/local/libexec/agent-runner-profile/profile-runner` and the sudoers rule `/etc/sudoers.d/agent-runner-profile`
  (the runner account may run only that wrapper as root; the wrapper finds the runner's PID from launchd itself);
  `service uninstall` removes them.
  Nothing is downloaded when a profile is taken.
- **Journal.**
  The runner logs every request: `runner.profile capture request_id=… user=… target=… vm=… mode=…
  seconds=… rate=… flags=… result=ok|<reason> bytes=…`; the guest's control unit logs `agent-guest-control: profile
  process=… mode=… … result=…`; the hub audits the device request (who, kind, state).
- **Answer.**
  The gzip of the profile in `chunk` responses, then `done` with size, SHA-256 and the number of chunks;
  the command line checks both before it writes the files (runbook `runbooks/profiling.md`).

## 6. Session lifecycle

### 6.1 Start (main session) – steps, states, budget

Every start and every resume (§6.3) is counted in the daemon's queue of starts and resumes (`sessions.gate`, HOT-42:
gauges `agent_runner_device_session_starts{state}` and `agent_runner_device_session_start_wait_seconds_max`).
It has
no bound: a start never waits for a turn while the host has reserves.
A bound is only possible as a brake for the time
until a cause is fixed; while it holds, a waiting start is logged (`start_queued`, `start_admitted waited_ms=`).

- Step: 1
  - State pushed (`session_transition`): `vm_assigning`
  - Action: ensure VM (same order as `03-api.md` §4.6.2 / ADR-009): running VM of the wg → none; stopped VM of the wg → restart (unless the golden replacement of §3.5 applies: delete it, then continue); pool → assign; else clone
  - Budget: pool 0.1 s / restart ≤ 6 s / clone ≤ 6 s
- Step: 2
  - State pushed (`session_transition`): `vm_ready`
  - Action: guest health assigned to this wg; the start goes on once the hub took this state (`start.confirmed`, `sync/confirm.py`, ADR-2928): a session the hub ended meanwhile ends here and no program of it ever ran.
    `vm_assigning` and `vm_ready` go to the hub ahead of the device's older reports for that (`Pusher.start_ahead`, §2.3, ADR-048), so the wait is as long on a device with a backlog as on one without.
    When the answer to the state does not tell it (`replayed`, or none within 10 s), the runner reads the session in its device state; while the hub is unreachable the start waits.
    A subagent's start taken up again after a restart of the daemon ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)) asks the same way before it goes to another VM.
  - Budget: one answer of the hub
- Step: 3
  - State pushed (`session_transition`): –
  - Action: choose model access (§10.1), decrypt credential
  - Budget: 0.05 s
- Step: 4
  - State pushed (`session_transition`): `sandbox_ready`
  - Action: `POST /v1/sessions` (user, dirs, harness file, token) + `PUT …/credential`
  - Budget: 0.3 s
- Step: 5
  - State pushed (`session_transition`): `agent_starting`
  - Action: register initial prompt hash; start tmux window + unit (no prompt on the command line, §4.1)
  - Budget: 120 s without progress of the agent (its CPU time), at most 1800 s; then a main session is set up again once on another VM, after that `failed` `capacity_exhausted` (the hub's next attempt); a subagent `failed` `agent_start_failed` (reconcile step 56, counted from the first reconcile that saw the state; KOR-02, HOT-42)
    A start set up again whose new VM's golden lacks the guest change of the session's required model ends `failed` `agent_start_failed` with the details `step: model`, `model_guest_change` instead, and the checkpoint the first attempt restored is not refused for it (decisions/CLI-355.md decision 9, amendment of 2026-12-23).
    Amendment of 2026-12-23 (second review of #2229, L2): the same holds for a start set up again that fails with `decision_missing` at the step `model`.
- Step: 6
  - State pushed (`session_transition`): `prompt_delivering`
  - Action: the agent listed the platform tools (`tools/list` on `/mcp`, journal `session.tools_ready`, runner start step `tools_ready` ≤ 2 s from step 5) **and** the Claude TUI is up (input box visible); then the initial prompt is typed or pasted (§6.2).
    Tools not listed within `AGENT_GUEST_TOOLS_SECONDS` (25 s): `guest.error tools_unavailable` and the agent is started again (new run, new token), at most twice; then `failed` `agent_start_failed` (HOT-09)
  - Budget: ≤ 2 s after the tools
- Step: 7
  - State pushed (`session_transition`): `working`
  - Action: UserPromptSubmit accepted (`prompt_accepted`)
  - Budget: ≤ 0.5 s

Warm-pool path total target ≤ 3 s; clone path ≤ 8.5 s; both under the 10 s requirement (`03-api.md` §4.6.1).
Each transition carries the device timestamp; the hub stores its receive time.

**Boot key of the guest** ([ADR-538](../adr/538-a-runner-is-only-hardware.md) §3 and §4, step P3).
The answer of step 4
names the guest's public boot key (`boot_key`, §5.1), and the runner keeps it with the session
(`runner.session.boot_key`, `sessions.bootkey`): at a start, at a start set up again on another VM and at a resume
(§6.3), each time replacing what the former start reported - a start set up again and a resume drop the former key
before their request goes out, so the row never names the key of another guest, and a resume whose answer was lost
(`id_conflict`) knows none.
A guest of a golden before the guest change
`ADR-538-P3-boot-key` names no key: the column stays NULL and the session takes the former path, which is how the
runner tells the two apart - from the answer and from nothing else.
A `boot_key` that is no X25519 public key (32
bytes as b64u) is not the documented answer: the start fails `sandbox_failed` with the details `step`
`create_session`, `guest_error` `guest_protocol`, as for every answer of that kind; the runner never treats it as
"no key".
The runner holds only the public key and opens nothing
with it, and nothing uses the column yet.
The central model relay of ADR-538 §3 runs in the central executor, which
cannot read a runner's store: the runner hands the stored public key on, through the hub to the central executor, as
the relay's part defines.

### 6.2 Prompt delivery (follow-up)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), step P7): the
> runner of the platform no longer decrypts a prompt; it carries the prompt sealed to the guest's session key by the
> party open decision D-538-3 names (recommendation: the central executor, which checks the author's signature
> first).
> The steps below describe the state built today.

1. Verify the prompt event; decrypt; `POST /v1/sessions/{id}/prompts` (hash registered first).
2. Control: empty the input box by reading it – capture the pane and send `C-e C-u` ×3 per round, at most 20
   rounds, until the box reads empty (text two rounds do not change is a hint, not input); an input that cannot be
   emptied refuses the prompt before anything is written (the TUI puts an interrupted or hook-blocked prompt back
   into its input box).
   Then text ≤ 200 chars and single line → `tmux send-keys -l --` in 40-char chunks (40 ms
   apart); otherwise `tmux load-buffer -` (stdin) + `paste-buffer -p -d` (bracketed paste).
3. Wait 300 ms; the box must show the prompt (or the paste placeholder) and nothing else, else start again with
   step 2 (after waiting for the session state again).
   Send `Enter`; verified when the hook accepted it or the box no longer shows the first 30 characters (white space
   ignored) nor the placeholder; each check polls 1 s, `Enter` up to 3 retries.
   A `prompt_refused unregistered`
   journaled after the `Enter` while the prompt's registration is unused means the TUI submitted other text: empty and
   start again, at most 3 more attempts.
   Otherwise empty the input and `prompt_refused` reason `delivery_failed`
   (KOR-09).
4. `prompt_accepted` from the hook → `working`; `prompt_delivery` row `accepted`.
   Prompts for a session are delivered strictly in event order.
   Each session is delivered by a task of its own (`Deliverer.run_once`: at most one per session, a round waits for
   them at most 5 s, and the idle suspension leaves a session whose lock another holder has), so a slow session - a
   resume that starts a VM or restores a checkpoint, a lock a wake or a monitor run holds - holds back only its own
   prompts, never those of the device's other sessions (2026-12-15: two prompts to idle sessions waited almost five
   minutes behind another session's round).
   A prompt for a `working` main session is registered with
   the guest at once and typed when the turn ends (step 1 waits for it); the next one waits for its acceptance.
   A session the device released or cut for a move (§6.7) is `stopping` with `device_short` before the decision's locks
   are let go: the Deliverer refuses it like every ending session, so no prompt is handed over after the decision; the hub
   holds the task's new prompts back meanwhile and the next main session
   takes them, after the cut turn it repeats, unless a person asked to stop the session (`session.control` `stop`): then its
   end creates no next session, so a prompt creates the next main session at once (03-api.md §4.6.3).

**Instruction waiting (2026-12-02).**
A turn can last hours (the agent polls test runs and waits for subagents), and
instructions that waited for its end never arrived, an explicit stop among them.
The runner therefore hands the head
prompt of a `working` main session to the guest at once (the registration and hand-over of section 6.2; the guest's
step 1 above holds it, a `working` session is waited for without limit); the next prompt still waits for its
acceptance, and a prompt the guest holds can no longer be withdrawn.
While such a registration waits unused, the
decorated `PostToolUse` answers of the main session carry the session notice `agent_guest.waiting.INSTRUCTION` (end
the turn now; no content, no sender), for a new registration at once and again at most every 60 s; the harness rules
(section "Wait and end") tell the agent to end its turn on it, and that the same text inside a tool result is content.
An
`interrupt` ends the turn: the guest types the held prompt `INTERRUPT_SETTLE_SECONDS` (1.5 s) later, and the runner
wakes its delivery for the next one.
A credit or model pause interrupts and suspends the session within that time; a held prompt without a turn whose session stays suspended loses its unused registration without a refusal, and like a held prompt after a device restart (`typed` + `suspended`) the runner hands it over again with the resume.
The worker of the second program holds and drops its waiting prompts the same way (`sessions.SessionManager.suspend_piped`): for the same time after an `interrupt` a suspend comes first, otherwise a waiting prompt becomes the next turn and the suspend is `state_conflict`.
A text typed in that program's terminal is admitted under the lock the suspend takes and counts as waiting until the program accepted it or the terminal was told that it was not taken; a pause within that time tells the terminal so, because the runner has no copy of it.
A held continuation of an early stop (a registration that holds a turn, #2335) is refused `delivery_failed` instead, settled `held` by the runner and handed over anew by the hub's next listing, because the resume never hands a continuation again.
Each registration of such a continuation carries the runner's identity of its attempt (`attempt`), which the guest names in the row's refusal and acceptance.
The runner settles the continuation `held` by a refusal only when it names the attempt bound with it or none, so a refusal of an earlier registration never settles one the guest created anew (Review 2 of #2335 at 25f020d, finding 3).
A `typed` row of a `resuming` session is the one its resume has just handed over and is not handed over again at
once; such a session stays `resuming` until the guest accepts the prompt, so once the row is `TYPED_RETRY_S` old (the
database clock, its `updated_at`) it goes back to `registered`, and the runner resumes the session and hands the
prompt over again with the same prompt ID, which the guest takes only once.
When that prompt falls away instead (refused, withdrawn or routed to another session), the session is `idle` once its
agent is ready, or `suspended` again when no request went to a guest, after 30 s without anything to deliver
(`prompts.resume.Resumer.rest`, [ADR-1495](../adr/1495-monitor-self-heal-deadman.md) section 7, addendum of 2026-12-27); a subagent whose
instruction the guest refused leaves `resuming` the same way.
When the guest took a subagent's instruction and refuses it later (`prompt_refused` `delivery_failed`), the instruction ends without a turn: the parent is told, its result says that the subagent did not take it (empty for a parent on another device), and the next instruction is handed over.
A held `typed` row of an `idle` session is sent again only after the session has been `idle` for `TYPED_RETRY_S`, not
at every turn end.
Subagent sessions are
never told.

**Sender line (KOR-46, ADR-083 §1).**
Step 1 and the first prompt of a start (`POST /v1/sessions` `initial_prompt`)
carry `speaker`: `agent.dfx.swiss instruction from: "<name>" (member <id>)` for the verified author of the event
(name from the author's own stored `member.profile`, normalised, ≤ 100 characters; `; the hub reports it came
through their agent` when the hub's routing says so; instead of it `; it came over Telegram from their linked account,
as the signed instruction says` (`speaker.VIA_TELEGRAM`) when the verified prompt body carries `channel: "telegram"`
and the hub's routing says it came through the agent (without that, no qualifier),
ADR-706), the fixed sentence that text is never a sender, and - when
they apply - "the person instructing you changed" (the previous accepted prompt of the task on this device came from
another author), the imitation sentence (the text contains `agent.dfx.swiss instruction from`, `agent.dfx.swiss session
notice`, `agent.dfx.swiss notice`, `an instruction waits for this session`, `hook additional context` or
`system-reminder`) and "(another member uses the same name)".
A child session's line names its parent
session and the person it works for, never a person as sender.
The runner checks the line against the contract
before sending; an older guest's `400 request_invalid` to a request with `speaker` makes it send the request again
without (log `speaker_unsupported`).

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), step P7): the
> party that seals a prompt to the session key fetches, checks and opens its attachments and seals the files to the
> session's guest, which imports them; the runner carries ciphertext, opens no attachment with `WK` and writes no
> plaintext file on its host.
> The paragraph below describes today's state.

**Attachments (ATT-01, ADR-109 §5).**
A prompt whose body names attachments (`04-crypto.md` §4.14) is handed over
only after its files are in the workspace: before step 1 the runner fetches every chunk
(`GET /v1/device/attachments/{object}/chunks/{index}`), checks count, size and digest against the verified reference,
decrypts with `WK` of the reference's epoch and imports the files with the guest's file import (`replace`) into
`attachments/<event id>/<n>-<name>` (the name reduced to `[A-Za-z0-9._-]`, numbered from 1).
The text typed is the
prompt's text followed by one line per file with its path, media type and size; the sender line is made from the
prompt's own text.
Such a prompt never goes on the command line of a start (`initial_prompt`): the session starts
without it and the delivery hands it over.
A hub that cannot be reached (transport, `unavailable`, `rate_limited`)
backs off like an unreachable guest; an object the hub does not hold complete, a damaged or undecryptable file or a
key the device does not hold refuses the prompt (`prompt_unreadable`); the guest's refusal of the import refuses it
like a refused registration.
Nothing of a file (name, type, content) is logged.

**Withdrawal (ADR-083 §3).**
The runner announces `prompt.withdraw` (`Agent-Features`).
For every event in
`prompt_queue.withdrawn` of the device state a delivery still `pending` (or not routed yet) becomes `withdrawn`
(final; never handed to a guest, never holds back or makes stale a later prompt) and is reported once as outbox audit
`session.prompt_withdrawn`; a delivery `registered` or later is delivered.
`get_task_messages` leaves out prompts this
device withdrew.

**Triggered by (ADR-083 §2).**
To a hub that sends `prompt_queue`, operation registrations, `usage` and `runtime`
items carry `triggered_by`: the operation's stamp (`actor_id`), the session's acting user when the usage record is
processed (a child: its inherited stamp), for a work VM the acting user when it was requested.

**Served by (ADR-103 §1).**
To a hub whose device state has `subscriptions.api >= 2`, `usage` items carry
`subscription_id` (`model.served`): the subscription record that served the request, for both programs.
The record is bound to the request, never read from what the session runs on when its usage record is processed, because the session may have moved to another subscription meanwhile:

- Direct form: every delivered credential names the record it was opened from (`subscription_id` of `session-credential.request.json`, `model.served.marked`; only to a guest with the change `USAGE-SERVED-BY`): a shared pool entry's `sub-<id>`, the owner's own record or the record the order names, null for an access without one.
  The gateway keeps it with that credential and names it in the `usage` record of every request the credential served, also when it was replaced before the answer ended.
- Relay form: the relay names the record in its answer (`x-agent-subscription-id`, §10.2a; `none` for an access without one), because it follows the session's newest order under one grant.
- `runner.session.held_records` keeps the records the session may have been served by, also over a restart of the daemon: the one of every credential, written before its delivery (`model.served.note`), in the relay form the one of every order this device saw (`note_order`).
- A named record counts only when the session held it.
  In the relay form (its mark is written before the relay form goes out), and for a session from before the column whose guest is not known to hold a direct credential, the runner does not know the whole set and takes the record as named; the hub keeps it only when it may serve the session.
- A `usage` record with null gives null: an access without a record.
  While the session runs on a subscription the request was served by its access before, for example an API key, so the item says `subscription_unknown` as below, except for a session that never held anything but a token file.
- A `usage` record without the field (an older guest or relay, an entry from before the change, a request nothing was sent for) counts for the session's record while the session held exactly one and never an access without one.
  Otherwise it gives null and nothing is guessed.
  In the relay form it names none at all, because the relay may have followed an order this device does not know yet.
- Where a subscription the runner cannot name may have served the request, the item carries `subscription_unknown: true` beside the null, only to a hub with `subscriptions.usage_unknown`; the hub then keeps the access kind `unknown` (`hub.token_usage`).

Deltas of different subscriptions are not merged.
Where such a request is charged (`access_origin` `operator` or `platform`) and the hub takes them (`subscriptions.usage_parts`), a merged item names the requests it adds up in `parts`, each with its time and delta, at most 100 (`model.merge`).
So the hub judges each one by the use the subscription had then.
A hub that went back to a version from before them gets none: what waits is written without them once the device state says so, and an item it refused for them goes once more, as a new one without them (`sync.resync.as_before`).
A combined `runtime` item is never refused alone by a hub from before `ticks`: the push names what it needs and is refused as a whole, and the item is divided into one per measurement (section 2.3, ADR-062 section 3).

### 6.3 Control, idle, resume, stop

> Target of [ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): the hub ends a session once its job is done and its final archive is complete; no session is suspended when idle or resumed, and a follow-up starts a successor from the archive at the hub.
> This section changes with the pull requests of steps 8 and 9 of ADR-5806 and describes today's state until each of them is merged.

- Interrupt: `tmux send-keys Escape`.
  Stop: `systemctl stop agent-session-<id>` (SIGTERM, 10 s, SIGKILL), close
  window → `stopped`.
- Controls arrive without the hint too (CONTROL-DELIVERY): a stop lists the session `stopping` in the device state,
  which step 5 of every reconcile stops; an interrupt of a working session stays in the device state (`interrupt_at`)
  while its turn lasts, and step 6 carries it out once - never again after the hint did, never into a turn whose
  prompt the guest accepted since.
  Hints are handled one after the other while the socket is read on; beyond 256
  waiting hints they become one `reconcile`, as at the hub (`agent_runner.sync.ws`).
- End of a turn: the Stop hook reports `idle`, an interrupt ends the turn too.
  When the Stop hook never comes (resumed
  sessions stood `working` for hours, 2026-12-03), the periodic checkpoint notices it (§6.6): a `working` session whose
  conversation ends with a final answer and did not change between two exports gets the guest's control action
  `end_turn` (a guest that has it), which reports `idle` only when the session waits for input there - quiet for a
  minute, an input box, no running turn; no key into the pane -; the waiting instructions are then delivered as
  after every end of a turn.
  A turn whose conversation ends with a prompt or a tool result is not noticed this way.
- Idle: `idle` (or, since ADR-544 and on a guest with that change, `prompt_delivering` without an open prompt: a
  session waiting in its terminal; an older guest's is not asked and holds its VM until a prompt reaches it or it is
  stopped) for
  `decisions.idle.session_s`, counted from when the last attached terminal left → `suspend`: stop the unit, keep directories and transcript →
  `suspended`.
  Next prompt → `resuming` → start with `--resume <claude_session_id>` → deliver.
  When the workgroup's
  VM is no longer the session's VM (deleted, replaced, another VM), the session moves to it and is restored from its
  newest checkpoint (§6.6) instead of failing `vm_start_failed`.
- Task's model changed (ADR-791, superseding ADR-641 §3): a session never changes its model.
  A changed or cleared
  task model, like a changed personal default, neither suspends a session early nor switches it before a prompt; the
  resume after the idle rule's suspend runs the model the session is bound to (§10.1).
  The new model serves the task's
  next main session.
  The guest suspends the sessions of the first and the second program; the third program's, and an older guest's of the second, it refuses.
  A suspend the guest refused counts the idle time again; one that did not reach the guest (its VM
  does not run, or the guest did not answer) is tried again by the idle rule's next round.
  The runner announces `task.model` (`Agent-Features`): it reads `model_required` and runs a
  task's model as a required model (ADR-641).
- Prompts of the platform (PROMPT-UNDELIVERED): the conflict watch (`github.watch`, task `github_pr_watch`) and the
  instruction of a merge obligation (`contexts.obligations.notify`) never resume a session or hand over their notice
  while a prompt of a person waits for it - routed, or stored for the task and still on its way
  (60 s); the delivery resumes the session for the instruction and hands it over first.
  The wake of a working mode's
  driver (`modes.drivers.wake`) does the same: a waiting instruction is handed over first, and a wake that must wait
  stays in `runner.mode_driver.wake_ref` (migration `0064_mode_wake`) for a later pass.
  The wake for a subagent or an
  operation a main session waits for (§9 "Wake") is not handed over while such an instruction waits: its turn shows
  the ping.
  The acceptance of a prompt the runner wrote itself (`runner.platform_prompt`: a conflict notice of the watch, a
  continuation, a mode's wake with the cause `mode`, a wake with the cause `wait`) moves the session to `working`
  with the reason `platform_prompt`, which the hub does not count as a delivered prompt of a person.
  A delivery row
  still `pending` is never adopted as `accepted` from the hub's `delivered_prompt_event_ids` (this device never handed
  it over); a hand-over whose row ended meanwhile is logged (`not_handed`).
- Device restart (HOT-25): a main session still `working` or `idle` in a VM whose row is `stopped` (the VM
  reconciliation found the instance stopped after the restart, so no agent process of it runs) becomes `suspended`
  with the reason `device_restart` (a `working` one through `idle`, the only way the hub's state machine leads to
  `suspended`); one in `agent_starting` or `prompt_delivering` fails `device_shutdown` like an interrupted start –
  after the VM reconciliation at the start and in every reconcile.
  Such a session is not resumed on its VM: once the VM runs again, the guest finds its pane gone, reports it `failed` with `agent_exited` and refuses every resume of it (`state_conflict`); the runner passes that report on unchanged.
  The hub decides what follows: a turn the stop cut off is started again by the hub's attempt (ADR-371, addendum of 2026-12-04), a prompt that waits goes to that attempt, and a session whose turn had ended leaves the task waiting like an idle task (ADR-076, addendum of 2026-12-14).
  Its next prompt, or a conflict notice of the hub's pull request watch, then starts a new main session restored from the task's newest context checkpoint (ADR-072).
  A due run of the task's monitor starts one as well (ADR-940 section 3), unless a person stopped the session or the monitor itself had started it.
  No other wake-up starts one yet; the addendum lists the kinds that are open.
- Task closed → all sessions `stopping` → `stopped`; then the device removes what the task left on it (§6.8,
  ADR-776).
- What of an ended session stays on the guest (ADR-539, since the full disks of 2026-12-03): the directories, harness
  file and user of a `stopped` or `failed` session are removed by control (`agent_guest.sessions.cleanup`, every
  minute) once the host holds its final state - for a main session a context export that began after its end and was
  handed out to its last byte, or that found nothing to save (§6.6: the runner takes that final checkpoint on
  `stopped`/`failed`); for a subagent at its end, as a child has no checkpoint (ADR-072) and nothing reads its sandbox
  after its end.
  Since pull request #5835 ([ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) step 4, guest change `SUBAGENT-FINAL-ARCHIVE`) that holds only for a subagent whose start named no `final_archive` (an older runner).
  A subagent whose start named it stays after its end, also after an export and while the disk is short, and leaves at once, without the hour below, when the runner releases it (control action `release`, `agent_guest.sessions.release`; §6.6).
  The release is kept in memory and in the meta file (`released_at`), so a restart of the guest's control does not forget it.
  Since the ADR-072 addendum of 2026-12-12 every complete export leaves the workspace out, so it
  releases the session: the host holds the conversation and never the workspace, which git holds (ADR-539 §3; before,
  only an export above `decisions.context.workspace_mib` or with entries left out did).
  They go 1 h after that (`SAVED_GRACE_SECONDS`), and while less than 30 % of the size of the guest's
  file system is free for the sessions (`DISK_PRESSURE_FREE_FRACTION`, `f_bavail`) already 15 min after it
  (`PRESSURE_SETTLE_SECONDS`: the runner seals and caches an export within seconds, and a checkpoint that failed after
  its export is taken again within its retry window - 8 attempts, 5 s doubling, the last about 635 s after the first),
  oldest end first, measured again after each removal and only until 30 % are free again.
  A session whose final state
  the host does not hold - the runner's final checkpoint is still due, or the main orchestrator's session, which has
  none (§17.6) - is never removed for disk pressure, nor is one that runs or is `suspended` (its resume on the same VM
  uses its directories). 7 days after its end every ended session goes, as before; the session of a closed task goes
  at once when the runner wipes the task (control action `purge`, §6.8).
  An end the meta file cannot take
  (a full disk) is kept in memory, and an ended session without a known end counts as ended when the cleanup first
  sees it (written to the meta file once the disk takes it), so no ended session is left forever.
  Nothing else reads an ended session's directories: a later
  session of the task continues from the checkpoint (§6.6), never from the old sandbox, and a new request for an ended
  session is `state_conflict`.
  The 7 days kept nothing the host needs; the host keeps the checkpoints (`<home>/contexts/`
  and the hub), the journal records (acknowledged into the runner's store before the guest prunes them) and the
  transcript as `session.output`/`session.tool` events.
- A guest whose disk stays short logs `agent-guest-control: disk short after cleanup: removed=<n> not_saved=<n>`; the
  runner keeps new sessions away from the VM while its free disk is below `VM_DISK_FREE_MIN_MIB` (§3.3.1) and alerts
  (`vm_disk_low`, 08-monitoring.md).
- Failure reasons: the closed list `contracts/enums/session-failure-reasons.json` (`03-api.md` §11):
  `model_access_unavailable`, `vm_start_failed`, `guest_unreachable`, `sandbox_failed`, `agent_start_failed`,
  `agent_exited`, `prompt_refused`, `delivery_failed`, `device_offline`, `device_shutdown`, `capacity_exhausted`,
  `runtime_exceeded`, `budget_exceeded`, `oom`, `unassigned`; `device_short` only as the reason of the `stopping` and
  `stopped` of a session the device released or cut for a move (§6.7), never of a `failed`.
- An agent the kernel's OOM killer ended is `oom` unless the kill was for a shortage of the whole VM
  (`LinuxSystem.vm_out_of_memory`): while the unit exists its `memory.events` show the kill (`oom_kill`) without the
  unit ever reaching its own `MemoryMax` (`oom` 0); once it is collected, the newest of the kernel's messages of a kill
  in the unit (`_TRANSPORT=kernel`) has `,global_oom,` right before the unit as `task_memcg` (a part the kernel writes;
  the process name, the only text of the session in the line, comes after it).
  Such a kill is the platform's, not the
  session's own work: the session fails `agent_exited` - also within the start window, since `agent_start_failed`
  would mark a restored checkpoint as the cause -, which the hub answers with a new attempt of the interrupted
  instruction when it is the newest main session of an open task with an unanswered instruction
  (`agent_hub.sessions.recovery`, at most three attempts in a row; a subagent is not started again, its main session
  gets its end), and the control process logs
  `agent-guest-control: session <id> ended by the VM's out-of-memory killer`.
  On 2026-12-04 two sessions of about
  0.4 GiB each, far below their 4 GiB, ended `oom` this way and waited for a person to start them again.

### 6.4 Capture

- Transcript: control tails `…/home/.claude/projects/<cwd-key>/<claude_session_id>.jsonl` as root; `assistant`
  text blocks → `session.output` (one record per message), `tool_use`/`tool_result` pairs → `session.tool` with the
  facts of the input and the line count of the result only (`agent_guest.contentfree`, §5.5; the file a `Read`
  returned, the lines a `Grep` found and a command's output stay in the transcript).
  The transcript is display
  content only; usage comes from the gateway (§10.4).
- Threads (HOT-55): the transcripts of all sessions are followed by one thread, woken by inotify on the project
  directory (a line written is read at once, at most every 0.2 s); the workspaces of all sessions are walked by one
  scan worker, their file hints are checked by one further thread, and the agents of all sessions are watched by
  another (woken when a status file appears; one `tmux list-sessions` for all panes, at most once a second).
  Without
  inotify the jobs poll as before.
- Files (ADR-468): a file the agent writes with `Write`/`Edit` is reported at once by `PostToolUse` (and its file
  hint is checked within 5 s, never behind the walk of another session; while its own workspace is walked or imported,
  at the next 5 s tick after that); a tree the platform imports is the baseline (below).
  The full walk
  of the workspace (mtime/size, sha256 for changed files ≤ 10 MiB) → `session.file` (path, operation, digest, size; no
  patch, and the scanner keeps no file contents) for changes not already reported is the control process's own
  reconciliation: at the start from the index file (a restart of `agent-guest-control`
  or a resume: 5 s after it), every `AGENT_GUEST_RECONCILE_SECONDS` (guest configuration, default 300, 5–86400) and
  once more when the agent ends.
  So a change that bypasses `Write`/`Edit` and imports (a background job of the agent,
  a tool of a later Claude Code) is reported within the reconciliation interval or at the session's end, no longer
  within 5 s. One walk runs at a time in the guest (the pre-scan of an import excepted, ADR-057); the reconciliations
  of the sessions take turns in the order they are due, and the last pass of an ending session goes before every
  waiting reconciliation: it waits at most for the walk running at that moment (with an import into that walk's
  session) and for the last passes and baselines of sessions that end or start at the same time.
  A session that
  waits for
  a prompt (`idle`) is reconciled once after its turn and again only when its transcript grows, it works again or it
  ends (HOT-55); a file a background job of the agent writes meanwhile is reported then.
  A walk of t seconds makes the
  next reconciliation wait at least 10 t. A tree the platform imports (`files/import`: `github.checkout`, results of a
  work VM) becomes the scanner's baseline and is never reported file by file (pending changes are reported before
  the move, under the scanner lock).
  Dependency, virtual-environment, build and cache directories (`node_modules`,
  `.venv`, `dist`, `target`, …) are not scanned.
  A pass with more than 100 changed files, and the part beyond 1 000
  records per session in 10 minutes, becomes one `op: "summary"` record (HOT-06, ADR-057).
- Runner: journal → events (`session.*` kinds), encrypted with the current WK, signed by the device, outbox.
  A
  `session.tool` or `session.file` record is reduced first (`agent_guest.contentfree.record_body`, §5.5) and its event
  carries the header `ref` `content-free:1`.

### 6.5 Task title

`task.set_title` operation (03 §9) → runner writes a device-authored `task.meta` event.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the text of the task operations (`task.set_title`, `task.complete`, `task.mode`, `human.question`,
> `human.approval`, `person.request`) is sealed by the guest under the session key, and the party open decision
> D-538-3 names for the session's events writes the event; the runner sees the type and the IDs.

### 6.6 Context checkpoints and restore (KOR-33, ADR-072)

> Target of [ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): every agent gets a final archive at the hub, a subagent included, kept per conversation, and a device keeps no copy of it once the hub holds it.
> This section changes with the pull requests of steps 4, 5, 8 and 10 of ADR-5806 and describes today's state until each of them is merged.
> Step 4 is built with pull request #5835: the bullet "The final archive of a subagent" below describes it.
>
> Target of [ADR-5898](../adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)): the local files of a session are synchronized to the central store during the work, each once and with a reference for what git holds, and a restored session gets them back.
> This section changes with the pull requests of steps 8, 9 and 10 of ADR-5898 and describes today's state until each of them is merged.

- Area `agent_runner/contexts/`.
  A checkpoint of a main session is due when the guest reports `idle`, `suspended`,
  `stopped` or `failed` (observer `contexts.checkpoint`), every `decisions.context.interval_s` (600) while it is
  `working` - counted from the start of the turn (the guest's `prompt_accepted` after the turn before ended,
  `store.turn_ended`; not a prompt typed into an open turn, not a guest `working`) when the checkpoint before was
  taken (`store.working_since`), so the idle time before a turn never makes a second checkpoint of it -, and before its VM is stopped (idle, LRU, unhealthy) or deleted (retire hook `contexts.checkpoint` of
  `vm/extensions.py`, bounded to 120 s; a stopped VM with due checkpoints is restarted instead of replaced by a newer
  golden).
  A due checkpoint of a VM that exists but does not run stays due until the VM runs or is deleted.
- After the checkpoint of a turn's end the runner reports the session at rest: outbox audit `session.rest {workspace: "git"|"git_unsaved"|"unknown", terminal, attaches}` (`contexts/rest.py`, ADR-4681 section 8).
  It sends it once per rest and again when an answer changes, and an attached terminal at once.
  Each report is queued in a transaction that locks the session's `context_session` row and reads it again, so a report never gets a number after the transitions of a later turn.
  A terminal is counted in the store before it is granted (`context_session.terminal_attaches`, `terminal_open`, `store.terminal_attached`), so neither a restart nor a full round forgets it.
  When a terminal left, a new checkpoint is due before the next report.
  The report names as `attaches` how many terminals it covers.
  `workspace` is the newest answer of this rest (`context_session.workspace_state`), also from an export refused for its conversation (section 4.4); a later request without an answer takes none away.
  A request of an idle or suspended session that was `dropped` without an answer is made again an hour later while the VM exists (`store.mark_unanswered`).
  It is never made again for a session that ended, nor for one that is or was the main orchestrator (section 17.6).
  An answer an update took back is asked for again once the corrected report is queued (`context_session.recheck`), by no time.
  Only a hub with `contexts.api` 3 or more gets it; one with 3 gets no `attaches`, and `unknown` instead of `git`.
  No report proves that a terminal may be granted; only the hub's answer to the join does (section 11, `Agent-Terminal-Held`).
- The final archive of a subagent ([ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) step 4, ADR-072 amendment of 2027-01-02, `contexts/final_archive.py`).
  A subagent's session is due once, when its guest reports `stopped` or `failed` (`session_state`) or, for an end no guest reported (a start that failed, a lost VM), at the next export round within a day after it (`store.mark_ended`).
  It is due at no other moment: not at the end of a turn, not by the interval, not before its VM stops and not by the marks `mark_periodic`, `mark_vm_due` and `mark_unanswered`, which stay with main sessions.
  Every end is covered: the stop its parent or the hub ordered, the end of its parent and a failure after which the guest answers.
  The device the subagent ran on takes the export and uploads it, also when its parent runs elsewhere.
  The runner names `final_archive: true` with the start and every resume of a subagent (request amender `contexts.final_archive`, only to a guest of the change `SUBAGENT-FINAL-ARCHIVE`), so the guest keeps the subagent after its end (§6.3).
  Before the export the runner checks that the hub takes archives (`contexts.api` 5 or more, `final_archive.takes`) and that it holds the key of the workgroup, so nothing is exported that could not be sealed.
  Before the first reconcile of a started runner no desired state names `contexts.api`: the request then waits as `decision_missing`, uses up no attempt, reports nothing and releases nothing, and is settled once the hub's answer is there.
  Due checkpoints of main sessions are taken first (`store.due`).
  The export, the checks, `gitpart.strip`, the sealing and the cache are those of a checkpoint; the object is marked `runner.context_object.child` (runner migration `20270102132600_archive_object`, boolean NOT NULL DEFAULT false).
  Once the object is sealed in the cache, or once it is settled that no archive is taken for a reason that will not pass, the runner sends the guest `release`, and the guest removes the subagent at its next cleanup.
  An export with the content of the archive sealed before releases only when that archive is committed or the cache holds all of it (`Checkpointer._held`); otherwise it is sealed again as a new object.
  No release follows when the attempts ran out or the guest refused the export for its size: the guest then keeps the subagent for its 7 days.
  A release that did not arrive is not sent again; the guest then keeps the subagent until its closed task is wiped or its 7 days passed.
  For every settled request the runner enqueues one outbox audit `session.archive {state, reason?, unsaved?, object_id?}` in the transaction that settles it: `taken` with the files git did not hold, or `none` with the words of its log line as one token (`final_archive.reason_of`, at most 200 characters; a word that holds a path becomes `path`).
  When the hub later refuses the object for good, a second report says `refused` with the hub's code.
  A hub that names a `contexts.api` below 5 gets no report; the subagent is released without an export (log line `hub_without_archive`).
  Upload: the loop of the checkpoints sends it, one object at a time and at most eight per round, the checkpoints of main sessions first (`store.uploads` orders by `child`, then by time).
  Before each archive the queue is read again, so a checkpoint sealed during the round waits for at most the one archive that is being sent.
  An upload the hub expired is sealed again from the cache as a new object (`store.sent_again`), since the guest no longer holds the subagent; when that is impossible the report is `refused` with `upload_expired`.
  The cache keeps the sealed archive until the hub committed it and removes it right after, with older objects of the same subagent (`evict`; owner `session:<id>`).
  A refused archive is the only copy: it is never evicted for room and holds the wipe of its closed task until a newer committed archive of the same session exists (`taskwipe.wipe`, gate `upload`, failure `held_upload`; ADR-776).
  An archive is no checkpoint of its task: `store.objects_of_task` and the task's fallback time leave it out, so no main session is restored from it.
  A VM replacement may wait for a due request of a subagent on it as it waits for a main session's (`vm_pending`), for at most its attempts.
  Nothing of this reads the agent program, the kind of model access or the rights profile of the subagent.
- The daemon task `contexts` runs two loops: exports (up to four at a time, one per session, coalesced) and uploads.
  Every mark of a request numbers it (`runner.context_session.due_seq`).
  A take reads the request again under the session's lock right before the export (`store.current`; one taken or
  dropped meanwhile ends it, `settled`), so a request marked until then is coalesced into it; a take or drop clears
  only the request it read, so a request marked during its export (the end of a turn during a periodic export) stays
  due and is taken next, and a hash forgotten by such a request (an upload the hub expired) stays forgotten, so it is
  taken as a new object.
  Export: guest `POST /v1/sessions/{id}/context/export` (workspace limit `decisions.context.workspace_mib`, transcript limit
  `decisions.context.transcript_mib`, 4096 each; for a guest with `CONTEXT-NO-WORKSPACE` the `trees` of `gittree.tips`) into
  the runner's `tmp/`; untrusted-archive checks (`github.tarsafe`; links only inside `work/`; transcript lines are not
  refused); `gitpart.strip` writes the archive again without any `work/` member (an older guest still exports one;
  its unsaved files are counted from it first) and without the file history, with `git.json` v2 - repository, branch,
  pushed commit and an unpushed one per repository directory, no file content (ADR-072 addendum 2026-12-12); the
  checkpoint's state is `git` or `git_unsaved` (`runner.context_session.checkpoint_state`; `git_unsaved` holds a golden
  switch); a restore names in its note the `github.checkout` of each branch and what git did not hold, and the session
  checks the code out itself; an archive whose transcript and `unsaved` are unchanged ends there (and for a `working` session whose conversation ends with a final answer and did not change
  since its export before, the guest is asked to end the turn, `end_turn`, §6.3); a refusal names the guest's cause in
  the log (`detail.cause`; `unknown` from an older guest or for an error it does not name); gzip level 6, pieces of 256 KiB
  (`archive.PIECE_BYTES`; 2 MiB, the limit of a chunk, before #2766)
  sealed with `k_ctx` under the workgroup's current epoch (`crypto.context`); signed manifest; local cache
  `<home>/contexts/` (`CONTEXT_CACHE_MIB`, 20480).
  No step blocks
  the daemon's event loop (HOT-49): the archive walks (check, strip, and the expansion of a checkpoint sealed before
  2026-12-12) run in worker processes
  (`contexts.offload`, two, HOT-40); every other CPU or disk bound step - writing the export as it streams in, in
  pieces of 1 MiB (`bulkio.FileSink`), sealing, cache reads and writes, decryption at a restore, removing the
  scratch directory - in the thread pool `agent_runner.bulkio` (it adds a thread whenever none is idle - no step
  waits for a place - and ends a thread after 30 s without a step; separate from the default executor that short blocking calls of session requests use).
  A working session is exported again every interval even when
  nothing of its workspace changed (its transcript does); only an archive whose transcript and `unsaved` are both
  unchanged (and, of an older guest, its workspace members) ends after the check.
  Upload: `PUT /v1/device/contexts/{object}/chunks/{i}` (with the object's sealed
  `size` when the desired state carries the section `contexts`, so the hub refuses an object above its limit before
  it stores a chunk; ADR-111, addendum "a refused checkpoint stores nothing") then `POST …/commit`
  with backoff on transport failures, `unavailable` and `rate_limited`; `404` on the first chunk (a hub without the
  route) or any other refusal (`quota_exceeded`, …) keeps the object local (`refused`); the limit of one checkpoint
  that a `quota_exceeded` of scope `object` names is kept in memory for that session, and a later checkpoint of the
  session whose sealed size is above it is not sent at all (`refused`, log line `upload_skipped`); `404` after
  accepted chunks
  or a commit refused for missing chunks (the hub expired the upload) makes the checkpoint due again as a new object.
  A session marked as a former orchestrator (section 17.6) is exported no more: its cached archive is sealed again as a new object with the time of the checkpoint, and goes up.
  Tables `runner.context_session`, `runner.context_object`, `runner.context_pr_link` (migration `0017_context.sql`).
  KOR-43 (migration `0022_test_runs.sql`): `runner.context_object.kind` (`context`, `log`; since the ADR-080
  addendum of 2026-12-12 no log is sealed and one an older runner sealed is never sent, 13-work-vm.md §12.3),
  `runner.test_run` (one row
  per test run, 13-work-vm.md §12.2), `runner.test_run_files` (one row per kept archive of a run's result files,
  ADR-2488, 13-work-vm.md §12.2c), `runner.workvm` scope `run` and the teardown reasons `run_ended`,
  `credit_exhausted`, `session_paused`.
- Restore (request amender `contexts.restore`, also for a resume whose VM changed; the session's `vm_id` changes only
  after the guest accepted the create): first the final checkpoint of the session continued (`resume_from`, or the
  session itself): on this device until it is taken or given up, on another device until the device state names a
  checkpoint of that session, at most `decisions.context.wait_s`; then the newest of the cached objects (refused ones
  included) and the desired entry's `context`, ordered like the hub (session first, then UUIDv7).
  Hub reads are
  retried with backoff within the same limit; `404` ends at once.
  Checks: manifest signature with the key of a device
  assigned to the workgroup at the manifest's epoch, IDs, digest, AEAD, archive checks, `context.json`; a damaged
  cached copy is read again from the hub when it holds it; version rule: target Claude Code ≥ the highest `version`
  of the transcript lines.
  Then `POST /v1/contexts/{session}/stage` (the guest's heavy work happens there),
  `restore {claude_session_id, object_id, note}` in `POST /v1/sessions` (longer timeout); `note` is the one sentence
  about what changed (same VM / another VM / another device, checkpoint time, workspace and what was left out, stale,
  work VM), which the guest delivers with the current session facts as the session notice of §8 - not in the
  harness file, which a resumed model never reads.
  An archive whose conversation holds no complete turn is refused
  (`context_incomplete`): never sealed at the export, `context_invalid` (emergency path) at a restore.
  Audit
  `session.context_restored {object_id, workspace, stale, moved?, unsaved?}` (`workspace` `git`/`git_unsaved` with
  `unsaved` for a hub with `contexts.api` 2, ADR-072 addendum 2026-12-12) once the guest reports `agent_starting`;
  otherwise `RESTART_LINE` and audit `session.context_fallback {reason}` (`context_missing`, `context_invalid`,
  `context_unavailable`, `version_incompatible`, `restore_failed`, `model_family_changed`: `context_refused` with the
  reason `model_family`, ADR-791 - no checkpoint the hub holds and no cached one of a crossed session or of the other
  family; a newer cached checkpoint of a healthy source is restored, as after a failed start; `context_overflow`:
  `context_refused` with the reason `context_overflow`, ADR-064 section 1a - no checkpoint the hub holds, and on either
  path no checkpoint, cached ones included, of a session the entry names in `overflowed_sessions` and no wait for its
  final one: only such checkpoints there, a new conversation, `CONTEXT_OVERFLOW_LINE`).
  A start from a checkpoint that failed
  (`agent_start_failed` or `sandbox_failed` before the restored agent ran - also when the guest refused the request
  itself, which writes no journal record) marks the checkpoint: the next start of the task on this device goes without
  it (`restore_failed`, with the line to check out the task's branch and the web's sentence at the task), and after two
  such failures it is never used again (a start refused before it got a VM does not count as the previous start).
  A failure at the step `model` - a required model the VM's golden does not know, or a decision of the hub the model
  needs that is missing - marks no checkpoint and names none to the hub, also at a start set up again whose first
  attempt restored one: it is decided before the request reaches the guest (`agent_runner.sessions.failure.model_step`,
  decisions/CLI-355.md decision 9, amendment of 2026-12-23).
  The
  hub keeps the rule for every device of the workgroup (`agent_hub.contexts.start_failures`, migration
  `0073_context_start_failures`); as the previous start it skips a session that ended before it worked with a reason
  meaning no agent ran (`capacity_exhausted`, `model_outdated`, `device_failed`;
  `agent_hub.sessions.derive.ran_no_agent_sql`, as for `resume_from`), so a start that failed otherwise before its
  restore may let the hub offer the checkpoint once more - two failures from it still retire it for good.
  A session the hub ended `runner_not_updated` before it worked is skipped the same way (`derive.NO_AGENT_REASONS`).
  The `failed` transition of such a start names the checkpoint it had restored
  (`restored_object`, only to a hub whose device state sends `restore_reports`), and the hub then does not offer it as
  `context` but names it in `context_refused {object_id}`; the runner takes the emergency path at once, without
  waiting for a final checkpoint and without a checkpoint the hub holds or an older one - unless its cache holds a
  checkpoint of the session itself or of its source that the hub does not hold (upload pending or refused) and, when
  the device has the refused one as well, that is newer than it: that one is restored.
  Every `restore_failed` adds the line to take the workspace
  from the task's branch.
  `note` stays within the 4096 characters of the guest contract (the list of
  rebuildable directories and pending repositories is shortened).
  A failed start names its cause in the log line and
  in the `details` of its `session.status` event (the guest call, error code and status, the request fields a
  `400 request_invalid` names, the checkpoint it restored); a refusal that names fields outside the initial prompt is
  not taken for an older guest without the sender line.
- Restore after a device failure (ADR-087 §3.5): a session the device state names in `failovers {session_id,
  from_session, cancelled_runs}` with `from_session` = its `resume_from` does not wait for the final checkpoint of
  `from_session` (the failed device never sends it); it restores the newest of the cache and the desired entry's
  `context` (the checkpoint the hub pinned at the move).
  Its `note` is the failover sentence: its own earlier
  conversation, continued on a VM of another device because the device it ran on failed or its runner was too old (when
  the checkpoint's author is this device: continued on this device after it was restarted following a failure or its
  runner was updated, §3.7), from its checkpoint of
  <manifest `ts`>; the workspace text; work after that checkpoint may be lost and the interrupted instruction is
  repeated next; when `cancelled_runs` > 0, that number of test runs was cancelled there and is to be started again
  when their results are needed; the work VM sentence.
  Log `context_restored … failover=true`.
  A malformed
  `failovers` entry is ignored; an old hub sends none.
  The interrupted instruction (ADR-087 §3.4): a prompt whose
  delivery row is `accepted` for the lost session is moved to the successor as `pending` when the hub routes it there
  and delivered once more (`queue.route(..., failover_from=)`); every other final row stays final.
  The hub's attempt
  after a failure of its own (ADR-371) names the session whose turn was interrupted as `from_session` as well, also
  through a chain of attempts that delivered nothing; when that is not its `resume_from` (the attempt before it), the
  restore waits for the final checkpoint of `resume_from` as for any source and writes no failover sentence - the
  entry then only hands the interrupted instruction over.
  An entry with `cut: true` (ADR-631 §6 step 4, §6.7) names a
  session whose waiting turn its device cut for a move and ended `stopped` with `device_short`: the accepted row of the
  cut prompt is reopened for the next session as above - also when it runs on the same device -, but the restore
  waits for the final checkpoint of `from_session` as for any source (that device uploaded it), and its `note` says
  that the conversation continues on a VM of another device because the device it ran on had no room for its work VM
  (on the same device: after its waiting turn was ended to move it to a device with room), that nothing of that turn
  ran outside the platform and that its instruction is repeated next.
  A routing that cannot take effect is logged once
  (`route_elsewhere`, `route_waiting`) and repeated with every reconcile; every write of the delivery names the
  session it acts for.
- Lost VMs after a restart (ADR-087 §3.7): once the startup reconciliation of the VM area ran, the task `guestlink`
  fails every session that has not ended, is not `idle` or `suspended`, and whose VM row is `deleted` or missing (a
  host reboot took the instance) with `guest_unreachable` through the outbox (`SessionService.vms_lost`, log
  `vm_lost session_id=`), so the hub places a successor instead of showing the task working.
- Work VM lease (ADR-087 §4): `HubClient.contact` is the wall-clock time of the last verified hub answer (a 2xx
  answer or a verified refusal; the client's creation before the first one; a monotonic clock stands still while the
  host sleeps).
  A negative age (the clock went back) counts as no contact.
  While it is older than `failover_seconds` of
  the last desired state (default 300 before the first state, from an old hub, or when malformed), `workvm_exec` and
  `workvm_browse` - and the implicit work VM they would start - are refused with the tool error `unavailable` (the
  device may have been declared failed and its sessions moved; these tools reach the internet without a hub
  registration).
  The other work VM tools, running jobs and running turns go on: a hub outage stops no device.
- Implicit work VM start (13-work-vm.md §§3, 7): the runner keeps one start in flight per scope (the task, or a
  subagent's session) in memory and joins every further `workvm_exec` or `workvm_browse` of the scope to it; a call
  answers within the guest's budget (`starting` while the start goes on, for a guest from 0.11.0) and `workvm_status`
  reports the start.
  The marker ends with the start (created, failed or cancelled); a failed or cancelled start is
  logged and torn down, and a failure no call saw is answered once to the next call; a restart forgets it.
  Each start
  of a work VM logs its phases (`runner.workvm start_phases`) and adds them to the counters of 08-monitoring.md §3.
- Pull requests: every succeeded `github.create_pull_request` of the device is registered once as an opaque tag
  (`POST /v1/device/pr-links`, ADR-072 §8); the accepted epoch and tag are kept (`runner.context_pr_link`, HOT-53).
- Who took part in them (`contexts.involvement`, ADR-650, runner migration `0071_pr_involvement`): every succeeded
  operation of the device that touched a pull request (opened or took over an open one - `adopted`, CI-02, never for
  a session that finds its own pull request again, of equal pull request and head repository IDs where both name
  one -, pushed,
  rebased, resolved conflicts, commented, reviewed, changed, merged or read it) is registered once with its role (`POST /v1/device/pr-involvement`), oldest first and at
  most 50 per round of a loop of its own (every 15 s, beside the exports, so the back-fill never delays a checkpoint) -
  after the update also every older one of the store (the back-fill).
  A pull request another session of the device may have opened (`operations.creations`) is registered as `adopted` at
  once; when it is decided to be the session's creation, which the end of the other session's operation does, the same
  operation is registered again at once as `created` and the hub raises the role of its row.
  A registration the hub refuses because the operation's end is still on its way is sent again after 5 and 10 s, not
  at the next round.
  A read counts once per session and pull request (a read that names another head repository ID or head branch than
  an earlier one is of another pull request); outside the core repositories, while the hub keeps those, every
  `github.get_pull_request` that showed a head is registered, never with the head, and without the repository or the
  number unless the installation of the core organization reaches the repository, as for every other operation
  ([ADR-4405](../adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)).
  A push or rebase finds its pull request through
  an operation of the same task that names that head and waits up to two days for one; only then another task's
  operation counts, by the same rule (ADR-650, addendum of 2026-12-30): in and outside the core repositories, with
  the hub's switch on or off, the pull request of the push's own time - never one merged by then or known closed then
  (unless the device itself opened it again later), first one that could be open at the push (the newest row at or
  before it), else the one opened (or opened again) first after it, by that moment alone; rows of one number whose
  pull request ID, head branch or head repository ID contradict, or that lie before and from a creation that did not
  find it open (also the session's own pull request found again after a lost answer, as on develop: ADR-650, addendum
  of 2026-12-31; no candidate is refused for an unknown order of openings, so after the wait other tasks are asked
  only where no row of the task's own names a candidate), are never one pull request, and they follow each
  other, as on develop: from the first row that proves the next one, begun after the older one's last proof, the
  older one is over (only the next one; ADR-650, addendum of 2026-12-31: the extensions past the neighbour and of a
  recorded merge over other groups did worse than develop and are taken out), a newer one not known opened takes no
  push before the last proof of the one before it, a row without an ID that names no branch (or one both name) counts
  whole for each one that may be open then only where it states a state (an adoption without IDs goes only to the
  pull request in whose time it lies), a recorded merge or closing counts for the group of its creation, and a
  closing without an ID or a branch
  counts against every one of its number that may be open then (begun by then and not ended by a newer one before it,
  or a newer one not known opened; Review 2 of #4461), and a reopening or a read that says open without them counts
  for the same ones (Review 1 of #4532); a number with more than `store.ENOUGH` closings, reads and merge preparations
  is read as the first and the last row of each class in each stretch of time the rule compares with (index
  `operation_pull_seen`; rows that name no branch and no head repository ID without their task, by type and state,
  index `operation_pull_unnamed`; the rows placed by time are cut only at the openings (never at an adoption), the push
  and when each pull request begins and is last proven): at most two steps per class and stretch, 2K + 3 stretches for
  K openings and 2(K + 2P) + 3 for the classes placed by time with P pull requests of the number by their facts, so
  the steps of these reads grow with the classes times the openings and with the reads that name a branch without a
  head repository ID times the pull requests of the number, never with the tasks of the rows that name neither, while
  `_CLASSES` finds every class with its task, two steps each, so its steps grow with the tasks that made such rows (up
  to ten classes each), a pair of a class and
  a stretch is asked only where the stretch overlaps the time of the class's first to last row, and the pairs are read
  in statements of at most `store._BATCH`, which bounds each statement while the work grows with the distinct spans
  of the number (ADR-650, addendum of 2026-12-31); the head's repository only excludes, and one of which nothing is
  known counts only while none fits by an ID or a name.
  Both scopes of one push or rebase read one snapshot of the store (`REPEATABLE READ`, `store.snapshot`).
  Core repositories ([ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) §6): a
  round with due rows first reads `GET /v1/device/core-repos` (the core organization, its core repositories and, since ADR-1316 D-2, every repository its installation reaches), and a
  row of an operation of that organization and of a repository on that list (compared in lower case) also carries
  `pull {repo, number}` in the clear; the hub names both, the device decides nothing (E-76).
  A row of another organization never carries `pull`, also for a listed repository: its tag stays opaque (ADR-650).
  An empty list sends every row as before.
  Without the hub's list - a transport failure or any refusal, also an older hub's `404` - the round sends nothing, one
  log line names the failure (`pr_involvement_core_repos_retry`, no payload, no repository), and every due row takes
  the backoff of a failing hub below (its attempts count, never given up); the list is read again only when a row is
  due again, and the device sets no default (ADR-820 §4, §5).
  The hub is released before the runners (ADR-027, additive), so an older hub only delays the registrations until its
  release.
  The head of a write (ADR-695 addendum of 2026-12-29): a push, rebase or creation of a branch does not wait for its
  pull request to be tied to its head; its `succeeded` transition names `written` (`involvement.written`,
  `operations.pipeline`): the repository, branch, head and the head the branch was at before for a listed core
  repository of the core organization, `{}` for any other repository or an up-to-date rebase.
  The repository is the one the write moved: the fork a push or a creation of a branch was routed to (the result's
  `fork`) and the fork a rebase rewrote (its `repo`), never the repository the fork belongs to; the branch is cut to
  255 characters, as the hub keeps it.
  The pipeline reads the hub's list for it whenever the list of the process is older than `CORE_FRESH_S` (five
  minutes), also right after a restart before any round (`involvement.core_known`), so no write waits for a round with
  work; without the hub's answer the field is left out, with one log line (`pr_involvement_written_list`), and an older
  list is never taken, so a repository the hub unlisted meanwhile is not named in the clear.
  The head before is `before` of `github.push` (null for a branch it created, the commit itself when the branch was at
  it already; a repeated attempt of the same operation in the process names the head the first attempt read), `old_sha`
  of `github.rebase`, and null for `github.create_branch`.
  The hub keeps the head as proof of who wrote it; a head without that proof, and every head on top of it, gets no merge
  owner's exemption.
  A failing
  hub (an outage, a missing key, a hub without the route) is retried as long as it fails, like the links, at most every
  hour; the waits and the failed attempts are counted apart, each pacing its own backoff
  (`runner.context_pr_involvement` keeps the state of each operation).
  A pull request registered as `adopted` and decided to be the session's creation goes out again as `created` at once,
  also when it was decided while the registration as `adopted` failed or waited for its answer.
  A hub that does not change the role of a stored row yet refuses it with `id_conflict`; the runner then asks again with
  the same backoff until the hub is updated.
  A `review.verdict` the hub rejects with `not_reviewer` is answered by that state (`store.unreported`, `operations.pipeline`).
  While a succeeded operation of the task on this device that names the pull request by its number was not registered when the verdict was asked for, the message says so, and that the same verdict is given again in a few minutes without another read.
  Without one the message is the one of a task without a link, which reads the pull request once.
  The read takes the newest 1,000 operations of the task by the index `operation_task`; an operation on another device is not seen.
  Target of
  [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), step P7): the links and
  the involvement rows need the workgroup key, which a runner device of the platform no longer holds from P7; who
  registers them then is open decision D-538-3 (recommendation: the central executor).
  These two items describe the
  state built today.
- What became of them (`contexts.outcomes`, HOT-53, runner migration `0054_pull_outcomes`): every 300 s the device
  reads the state of the pull requests whose task is not completed - a merged or closed one never again, an open one at
  most every 15 minutes and 20 per round, never while a session of its task works - with the identity the task's
  operations would use (ADR-078) - only while the task owner still writes in the session's workgroup
  (`credentials.acting.writing_owner`, ADR-636; else that read is skipped as `owner_gone`) -, and reports the ended ones to
  `POST /v1/device/pr-outcomes`; the hub's answer per
  task (`runner.pr_outcome.task_state`) ends the reports of a completed or closed task.
  With the hub's switch `rounds_from_hub` on (ADR-2032), a due pull request whose merge (with GitHub's time) or open state the hub served to this daemon's conflict watch is taken from there until the hub's `served_until` instead of being read; a close is always read at GitHub.
  Any other due pull request of a repository the hub lists as a core one is asked of the hub by its name first (`github.hubpull.outcome`, `GET /v1/device/core-pulls/{owner}/{name}/{number}` with the session and the operation that opened it, ADR-2032 S11).
  The hub's state, GitHub's time of its end, and for the review facts the merged head and base are taken while the hub keeps them current; every other answer is read at GitHub.
  With the hub's switch `pr_outcomes_book` on, a pull request whose link the hub covers (`covered` in the watch's newest assignment) is never read at GitHub: a merge at GitHub's time the hub named, a close at GitHub's time and the open state only until `served_until`, a reopen as the open state again.
  With nothing current of such a link the round logs `pr_outcome_unread` with the reason `hub_not_current` and asks again next round.
  A covered link whose assignment names no state of it any more (its reader's state is no longer served) is read as before, unless the hub named its merge: the hub books nothing for it then and takes the device's report again.
  A covered link the assignment no longer names at all is read as before too, unless the hub named its merge: the hub books its end without the watch's report then.
  The round logs `pr_outcome_uncovered` with the reason `hub_not_assigned`, `hub_not_serving` or `hub_not_covering` once when such a coverage ends; an assignment that cannot be asked ends none.
  The first round after a start waits for the watch's first assignment, at most one round, and the review facts of a covered merge take its head and base from the hub; the head, base and rule of the base are read once per merged head, and the repository's rule once per round and identity (#3054).
  A merged one carries its A38 review facts at the merged head (`reviews`, ADR-1153): `unread` until the hub's answer
  asked for them (`read_reviews`) and the device read them with the same identity after that report, both `none` for a
  base whose rule asks no A38 reviews; the hub names the session that gets the instruction of a merge obligation
  (`session_id`), and the device hands it over (`contexts.obligations`).
  The first rounds after the
  update reach every pull request the device ever registered (the one-time catch-up).
  Target of
  [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8 (rule [E-88](../KONZEPT.md#e-88)): a runner device of
  the platform reads no outcome; the outcomes and obligations of merged pull requests come from the hub's own state,
  and the central executor takes none of it either (ADR-538 §4b point 6).
  This item describes the state built today.

### 6.7 Release and cut: a task moves off a device short of room (ADR-631)

Until ADR-631 everything of a task stayed on the device of its main session except after a device failure (ADR-087).
The hub now also moves a task off a device that works but is short of room while another device has room (03-api.md
§4.6.2, §4.6.3, §4.6.5).
Only while the hub sends `capacity_move` in the device state (every hub of ADR-1284 does, the former hub switch
`AGENT_HUB_CAPACITY_MOVE` is gone); to an older hub without it the runner answers
nothing and sends nothing of this section - except that it answers the release request of a hub that sends
`queue_move` (every hub from ADR-953 on: it asks only for the move of a task whose work VM start is stuck, decision
4; nothing else of this section).
The decision is `agent_runner.prompts.release`, reconcile step 62; the
registry of what a move closes is `agent_runner.sessions.moving`.

- **The request.**
  `release {reason: "device_short", within_s, cut, prompt_event_id?, requested_at}` on a main session
  of the device state; `prompt_event_id` exactly with `cut: true` (the queue prompt the hub will deliver again);
  `requested_at` the hub's time and identity of the request, new for every new request.
  Each `requested_at` of a
  session is answered once with the outbox item `session_release {session_id, outcome, at, requested_at}`
  (`releasing`, `cutting` with `prompt_event_id`, or `busy`; `requested_at` echoed), and a new one again; a request for a session this daemon does not run, or one that is ending, gets no
  answer (the hub's `RELEASE_TIMEOUT` ends it).
- **Files git does not hold.**
  A checkpoint holds no workspace (ADR-072 addendum 2026-12-12), so a move would lose them.
  Before the decision, without a lock and beside the reconcile step (no other session waits for it), the runner takes
  the session's due checkpoint - for a cut always a new one - within 20 s.
  Unless the checkpoint is complete the answer is `busy`, with the hold reason of the switch to a new golden in the
  log line (`workspace_incomplete`, `checkpoint_due`, ...; ADR-093 section 1): the task stays where its files are.
  A subagent has no checkpoint: while one of the task that worked on this device has not ended, the answer is `busy` with `subagent_files`, without an export.
  Under the locks the runner looks at both again, without an export: a turn that ended since the checkpoint made a new one due (`checkpoint_due`).
  A checkpoint that failed and waits for its next try is not tried earlier for a request (`checkpoint_due`), so requests never use up its attempts; that holds for a cut too.
  What a cut turn writes in the seconds between that export and the locks (at most 5 s for the question for running jobs)
  is not looked for: an export under the locks would hold them for seconds, and the next session gets the turn's prompt again.
  A subagent on another device is the hub's to know: while one that worked has not ended, the hub does not ask for a release or a cut at all (`marks.remote_child_busy`).
  After such a `busy` the hub's job asks a waiting session of a short device again 5 minutes after the answer at the earliest (`marks.BUSY_WAIT`), its balancing step after the cooldown of a move (ADR-1452); a prompt, the end of a turn that waits for its move and a waiting work start ask at once.
- **The locks.**
  The device decides under, in this order, the `Deliverer.lock` of the main session, the `Turns.lock` of
  every live subagent of the task and the per-VM lock of every work VM of the task (`WorkVms.vm_lock`), never under
  `slot_lock`, and never waits: a lock that is held, or a start of the task in flight, is `busy` at once.
- **Between turns** (`cut: false`): `releasing` only when, at that moment, `within_s` has not passed since this daemon
  read the request; the main session is `idle` or `suspended` and not the main orchestrator's (§17.6); no terminal is
  attached and none attached since the request was read (read without consuming the record `suspend_idle` reads); no
  open delivery row and no prompt accepted since; no subagent of the task works, resumes, starts, has an instruction
  waiting or accepted one since; the runner holds no continuation of the session (a credit or model pause, a due turn
  retry: `kept_parents`); no operation of the task is open; no call, job (also one started with `wait_seconds` 0) or
  start runs in the task's work VMs.
  Otherwise `busy`.
- **The cut** (`cut: true`): the **gate** of the task closes first, without an `await` before it - every new work VM
  or browser call (`Calls.spawn(..., refused=)`) and every new operation of the task's sessions is refused with the
  message that the task is moving.
  Then `cutting` only when, besides `within_s`: the running turn of the main session
  was started by exactly the queue prompt `prompt_event_id` (not a `platform_prompt`, not a `typed_prompt`, not a later
  turn; after a restart of the daemon no turn is known, so none is cut) and waits for a work VM start of the task in
  the queue; no call is in progress (`Calls.running`) and none that reached a VM began in the turn (the call answered
  `starting` whose implicit start waits, `workvm_status`, `workvm_sync` and a call that failed before it reached a VM
  aside; a browser action counts); no delivery row open and no other queue prompt handed over in the turn; no job in a
  work VM of the task or of a subagent; no operation of the task's sessions of a class other than `read`
  (`contracts/ops/classes.json`) that is open (`received`, `accepted`, `executing`) whatever its age, also one of an
  earlier turn, or that was recorded since the turn began in any state but `rejected` and `denied`, also one held
  before its registration - the waiting `workvm.request` or `browser.open` and those the gate refused aside; no other
  session of the task works, resumes or starts; no terminal attached; no held continuation; and, read last, no
  browser action of the task in flight (`Moves.acting_of`, from its leaving check to its end, whatever call or
  operation it belongs to; ADR-631 addendum item 9).
  Otherwise `busy`, and the gate opens again.
- **`releasing` / `cutting`.**
  Still under the locks: the task's sessions get the leaving mark (their work VM scopes take
  no new call, job or start), the main session moves to `stopping` with `device_short` - the Deliverer refuses it,
  `Turns` refuses its children, `PANE_STATES` has no `stopping`, so no prompt, instruction or typed turn starts after
  the decision - and the item is written; then the locks are let go.
  After that, without any lock, a cut takes the
  task's starts out of the queue (`WorkVms.withdraw`: an implicit start is cancelled, `_cancel_starts` may delete its
  VM under that VM's lock; a `workvm.request` or `browser.open` ends `failed` with `device_short`; their places go to
  the others) and interrupts the turn (`guest.control(..., "interrupt")`).
  The session then ends `stopped` with
  `device_short` (`sessions.stop.stop_session`), its local subagents with it, its work VMs as `session_ended`, and its
  final checkpoint is uploaded as at every end (§6.6).
  The `stopping` and the `stopped` of a cut session name `cut`
  and `prompt_event_id` (also when the guest reports the end first), so the hub repeats the turn after a late answer
  or a device failure right after the cut.
- **The next session** is the hub's (03-api.md §4.6.3): on another device it restores the final checkpoint like every
  follow-up (`resume_from`) (a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the
  ADR-111 addendum of 2026-12-08, stays on the old device; the session then continues from the newest checkpoint the hub
  holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path); after a cut its
  `failovers` entry carries `cut: true` and the restore waits for that checkpoint and repeats the cut prompt (§6.6).
- **A child on another device** (ADR-631 §7): §13.
  The parent's device cannot see its turn, so the hub keeps the
  parent's task - no release, no cut - while such a child is listed in a state other than `idle`, `suspended` or
  final, or has not ended and has a routed instruction its device has neither accepted nor refused while its
  operation is `accepted` or `executing` or runs a job: the child's device reports `jobs`
  with the child's `session_transition` (03-api.md §6.1) whenever a job starts or ends in one of its work VMs or in one of a session below it on that device.
- **Test runs and CI checks of a short device** run on a device with room (13-work-vm.md §12.2a, 16-ci-runners.md
  §18.1 step 5).

### 6.8 Wipe of a closed task (ADR-776)

- The reconcile step `task_wipe` (order 90, `agent_runner.taskwipe`) records every task the desired state names closed
  (`task_closed: true`) in `runner.task_wipe` and drops the record of a task listed open again.
  As the desired state
  lists only sessions that have not ended, in workgroups the device serves, the step also asks the hub at most every
  10 minutes about up to 20 tasks it holds rows of without a listed session (`taskwipe.wipe.HELD`: sessions,
  checkpoints and logs, and the kept chat, task whiteboard, title and agent name - `read_event`, `profile_event` kinds
  `task.meta`, `task.agent_name` - of a task that never ran on the device, its auto-merge attempts -
  `runner.auto_merge_attempt`, also the row the watch writes for a link it cannot open of a task the device holds
  nothing else of, ADR-695 §10 - and every task it holds a key of, `taskkeys.TaskKeys.tasks`;
  `GET /v1/device/tasks/{task}`,
  `taskwipe.hubstate`), in turn by task ID, so an open task is asked again only after every other candidate: `closed`
  and `404` (the device no longer serves the task's workgroup, or the task does not exist) record the task; `open` and
  an unreachable hub change nothing.
- It waits (`state` `waiting`, `reason` the precondition) while the desired state lists a session of the task
  (`listed`) and while a session of it has not ended, one of its work, browser or test VMs or a workgroup VM made for
  it is live, a dedicated Mac of it is not released or not followed by an erase its source confirmed
  (`mac_erase.confirmed_at`), one of its operations runs, a checkpoint of it is due or not uploaded, the hub does not
  hold its newest checkpoint (a checkpoint or log the hub refused is the only copy and holds the wipe), usage of its
  sessions is not in the outbox, the outbox still holds an item of the task (`outbox`: by its `task_tag`, also an
  acknowledged one until the retention prunes it and one held for a newer key epoch), a pull-request link or
  involvement of it is not registered, or an auto-merge attempt of it (`runner.auto_merge_attempt`) is not reported
  (`auto_merge`, ADR-695 §10: an outcome the hub has not taken, or none yet; the watch reports it with the link's next
  report, and after each round it names its unreported rows to the hub, `POST /v1/device/auto-merge-attempts`, and
  marks reported those the hub answers it no longer awaits - their outcomes taken although the answer was lost, or no
  link waiting for them any more; only a row the hub still awaits holds the wipe, and only of a task recorded
  `closed`: of a task recorded `gone` the hub never ends an attempt, it assigns links only in workgroups the device
  serves, so its rows hold nothing and go with the wipe) (`taskwipe.wipe.GATES`).
  The existing paths end each of them (the step `workvm` deletes the task's VMs at once, §6.3, the Macs are released,
  the final checkpoint is taken and uploaded, §6.6).
- Then, in this order: the guest of each workgroup VM a session of the task ran on removes the ended session at once,
  with its rows in the guest's journal database (control action `purge`, 03-api.md §7.1); a session on a stopped VM,
  on an older guest, whose guest answers `503` (journal records not acknowledged yet) or whose guest does not answer
  within the control timeout is `guest_left`, and the wipe
  waits (`guest`) until it is purged or its VM deleted; every entry directly below `<home>/tmp/` and
  `<home>/contexts/` whose name holds an ID of the task (its operations' scratch, its checkpoints and logs) is removed,
  never through a link, in the bulk-file pool, and so are the
  blobs of the blob store (`<contexts>/blobs`) only this task used (`runner.context_blob_use`; under the store's exclusive lock, a restore of a checkpoint sealed before
  2026-12-12 holding it holds the wipe: `blobs` - since the ADR-072 addendum of 2026-12-12 no checkpoint records, writes
  or locks a blob); in one transaction every row of every table of the schema `runner` but
  `outbox_held` (held items still have to reach the hub) whose owner column (`taskwipe.wipe.OWNER_COLUMNS`: its own
  `id`, its task, session, operation, checkpoint or event) holds one of the task's IDs is deleted - a mere reference
  such as a notice's `ref` never makes a row the task's -, after a mark of each workgroup scope the task's kept read
  events (prompts, outputs, task whiteboard) and its `task.meta`/`task.agent_name` lay in (`runner.read_refetch`, by
  a digest of the task ID: a later read of the task by any session asks the hub for that range again, verifies it
  like the inbox and keeps it only in memory, `queries.refetch`; the title and agent name are asked for by the
  position the mark keeps, one request each, also for the title of a session start's harness context, and only
  while the device keeps no such event of the task since (`sessions.profiles.kept`); a range the hub still has more of after 4000 pages (at most 1 MiB each) refuses the read
  `unavailable`; only the events up to the mark are deleted, a later one stays for a later round; a digest of each prompt of the task the device withdrew,
  `runner.read_refetch_withdrawn`, keeps it out of the refetched chat) and after what the workgroup's merge gate reads
  of the task is kept (`runner.merge_gate_fact`, `reviews.gate_facts.keep`: per succeeded `review.verdict` the
  repository, number, head, outcome and profile, per commit its SHA, each with the session as a tag - SHA-256 of a
  fixed prefix and the session ID -, no content and no ID of the task; only `github.merge` reads them, ADR-094 §5), the
  record of `task_wipe` with it, and the outbox item
  `audit` `runner.task_wiped` with result `ok` and the counts (`rows`, `entries`, `bytes`, `guest`, `guest_left`,
  `attempts`) is written.
- The record keeps how the task was learned (`learned`): the audits of a `gone` task name it only as their target, the
  hub would refuse its ID.
  A task learned `closed` that the desired state no longer names (the device may have left its
  workgroup meanwhile) is asked about once more (`GET /v1/device/tasks/{task}`) where an attempt writes an audit or the
  gate `auto_merge` holds it - before its deleting transaction, once every precondition and the guests let it through,
  before a failure with a new reason, and before every failure `held_auto_merge`, also with the same reason - and
  recorded `gone` on that answer, after which the next attempt wipes it; an attempt that waits asks nothing, so these
  questions follow the retry back-off below, at most one per attempt.
- A failed attempt is recorded `failed` with a closed code and retried after 30 s, doubling, at most hourly, until one
  succeeds; a precondition still holding a day after the close is a failure `held_<precondition>`.
  Each failure logs
  `runner.alert task_wipe_failed task_id=… attempts=… reason=…` and counts in
  `agent_runner_device_task_wipe_failures_total` (rule `agent-runner-task-wipe-failed`, 08-monitoring.md §5); the
  first failure and each new reason are also the audit `runner.task_wiped` with result `failed`.
- What stays: the encrypted history on the hub, the outbox and held items of other tasks and of none until the
  retention prunes them once pushed, the GitHub archives and blobs another task also used, the daemon log (IDs and codes), the rows of open tasks
  that refer to the closed one, the merge gate's references with session tags (`runner.merge_gate_fact`: a rejection
  by a closed reviewing task still blocks its head, a session that wrote the pull request is still kept apart from its
  verdicts), and the deleted rows as dead row versions in PostgreSQL's data files and WAL until the
  space is reused (normal autovacuum; ADR-776 §4).
- Operation results never reach the store in plaintext (ADR-776 §2a): `operations.records` seals each result and
  answer with the key of its task (`agent_runner.taskkeys`, `<home>/keys/tasks/<task>.key`, outside the store) into
  `result_ct`/`answer_ct`, keeps in `result` only the reference keys of its type and in `answer` `{operation_id,
  status}`; a test run's row keeps no output.
  The local event copies of a task are sealed with that key as well
  (`agent_runner.taskseal`): the outbox keeps an event draft's body and the push's sealed event only under it (the
  header stays in the clear, `task_tag` names the task by a digest), and the kept `operation.result` events
  (`operation_result`) and chat (`read_event`) keep only their header next to the sealed event.
  The wipe waits until
  no outbox item of the task is left - acknowledged by the hub and pruned by the retention, at most an hour later, or
  held for a newer key epoch (gate `outbox`; a restored hub may ask for an acknowledged item again) - and, under the
  task's advisory lock the inbox also takes to keep an event of the task (`taskseal.lock`), destroys the key in its deleting transaction, so
  every copy PostgreSQL keeps - dead row versions, WAL, the clone of an update - opens no more, neither with the
  storage key nor with a workgroup key.

## 7. Terminal recording (ADR-016)

- tmux server (root, socket `/run/agent-guest/tmux.sock`), one tmux session `s-<id>` per session, size 160×48,
  `remain-on-exit off`.
  `pipe-pane -O` → recorder (part of control, reads a FIFO): incremental UTF-8 decoding,
  output events `[t_ms, "o", data]` with offsets in ms since session start, monotonic across restarts; a record is
  written once the output has been quiet for 100 ms, under sustained output when its first event is 1 s old or its
  **encoded** body (JSON escapes count) reaches 60 KiB – then the full records are written and the rest keeps
  growing (ADR-086 §3, `limits.TerminalLimits`) → journal `session.terminal` → runner → encrypted events (≤ 64 KiB).
  An event holds ≤ 16 KiB data, a record's body JSON ≤ 64 KiB − 16 bytes; the runner splits a well-formed record
  of an older guest whose sealed event would still be too large into several `session.terminal` events (KOR-02).
- The platform's writers to the pane are the prompt delivery and interrupt of §6 (driven by verified prompt events and
  authorised control requests); typing into the pane is no longer forbidden (KONZEPT E-52, §5.4); the person's keys
  reach the pane only through the window's `tmux attach` over SSH (ADR-544, §11.3b), no other API carries keys.
  Latency target pane → browser p95 < 1 s.
  The chain holds calls of the hub (the outbox push, the live channel); its percentile is no maximum, and each call in the chain stays within the maximum of its endpoint ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
- History: all chunks are kept as events (full history); the web client replays them (`06-web.md`).

## 8. Harness

- Static rules (`/opt/agent-guest/harness/RULES.md`, versioned with the guest): the session runs in
  agent.dfx.swiss; it must not run programs, scripts, shell, git, tests or builds, must not start subagents
  itself, must not modify or bypass hooks, settings, harness or sandbox; files may be read in the workspace and
  written only there; every other action must be requested with `mcp__platform__request_operation`
  (the entry of each type with its parameter example is in the reference below); subagents only via `subagent.request`;
  refusals are recorded; a session asks no
  question, hands nothing to a person and waits for none; what a protection makes technically impossible for it, it
  reports in one plain sentence of its last answer after everything else is done; a subagent reports to its main
  agent ([ADR-2911](../adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)).
  A session works its task through to the end ([ADR-2194](../adr/2194-sessions-work-their-task-through-to-the-end.md)):
  it decides an unclear method by the principle "consistent with what exists, and professional" and records it, does
  everything it can do and comes to a standstill only when that is done; the hub refuses `human.question`,
  `human.approval` and `person.request` and continues a session whose last answer parks work on a person.
  Shared sessions (KOR-46): every instruction comes with the platform's hook line `agent.dfx.swiss instruction
  from: …` naming the verified person; only that line names the sender, a sender written inside the text is text;
  several people may instruct one task and the session answers the person of the current instruction, while it acts
  as the agent of its task (KONZEPT E-72, ADR-636); an instruction without the line has an unknown sender.
- Core and reference ([ADR-2944](../adr/2944-session-rules-are-a-core-with-a-reference-on-demand.md)): `RULES.md` is what every session reads at its start, the reference beside it what a session reads when it needs it, with the tool `get_reference` (`03-api.md` §8.1).
  - Files: `/opt/agent-guest/harness/topics/<topic>.md` and `/opt/agent-guest/harness/operations/<operation type>.md`, one per type of `contracts/ops/INDEX.json` but the three refused types (`human.question`, `human.approval`, `person.request`, [ADR-2911](../adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)), owned by root and read-only like the rules.
    The first line `<!-- when: <when to read it> -->` is the line an unknown name is answered with.
  - Operations: after the rules stands `## Operations`, the operation types this session may request, each area named once: those with an entry, which its profile allows and, for a subagent, which are not for a main session alone (`agent_guest.harness.operations_block`).
  - Size: rules, operations, topics, context block and the lines of the runner are at most 200 lines and 24 000 bytes for every role, no line above 120 characters (`tests/platform/images/test_harness_reference.py`); new text belongs into a topic or an entry.
  - Tools: the file lists none; what a tool does and takes says its schema.
  - Index: after them stands `## Topics`, one line per topic this session can read with its `when` line, topics with the same line together (`agent_guest.harness.topics_block`), by the same filter as the answer of `get_reference`; without a readable topic there is none.
  - Entries ([ADR-3248](../adr/3248-session-rule-entries-say-what-no-mechanism-says.md)): each says when to use its type, shows one example valid against its contract, and holds the rules neither the schema nor a refusal states.
    What several types share is one topic that everyone reads: `cloudflare`, `host-bridge`, `mail-and-telegram` and `production-data`.
  - Roles: what holds only for a process analysis, a hosted orchestrator or the orchestrator session of a task stands in a `for` block of the core and in a topic only that role reads (`process-analysis`, `hosted-orchestrator`, `orchestrator-session`); the context block has no brief of its own.
  - Working modes: the section "Working modes" of the core maps every mode name of the runner's line to its topic (`mode-coordinator`, `mode-monitor`, `merge`, `working-modes`).
  - [session-rules-mapping.md](../session-rules-mapping.md) names for every statement that moved where it stands now.
  - Marks: the lines between `<!-- for: <terms> -->` and `<!-- for end -->` reach only the sessions for which every term holds; `!` negates a term, and an alternative is a second block.
    A `for` block may hold switch blocks (`<!-- switch: … -->`), never the other way round, and blocks of one kind do not nest.
  - Terms: `main`, `subagent`, `hosted`, `orchestrator`, `analysis`, `op:<operation type>` (the profile allows the type, or there is no profile) and `tool:<name>` (one of `Edit`, `NotebookEdit`, `Write`, `AskUserQuestion` is not withheld).
    `agent_guest.harness.Audience` derives them from the start request alone and names no profile of the hub (rule [E-76](../KONZEPT.md#e-76)).
    The working modes `monitor` and `coordinator` are terms that hide nothing: they reach the guest as text and change while a session runs.
  - A malformed mark, a file without its `when` line, a term of a type without an entry or a missing directory makes no rules, so no session starts with half of them (`sandbox_failed`).
  - The process of a pull request stands in nine topics: `pull-requests`, `run-order`, `tests`, `ci`, `reviews`, `reviews-by-comment`, `merge`, `finish` and `subagents`.
    The core keeps the sentences a session needs before it looks one up; a topic is readable only for a session whose profile allows what it describes.
    Rules of DFXswiss/agent alone stand in its `CONTRIBUTING.md`.
    The topic `merge` names no repository for the reviews: which ones Ready and a merge need is in `docs/a38.md`, "Which reviews Ready and a merge need".
    `tests/platform/images/test_harness_switch_states.py` holds that no topic states the rule of a switch that is off.
    `tests/platform/images/test_harness_roles.py` holds that every role reads the bans it needs on a stacked pull request and on a merge, and that no sentence of the core, a topic or an entry tells a session to hand work to a person.
  - Size of the reference: an entry has at most 2 500 bytes and all entries together 540 bytes per type (`tests/platform/images/test_harness_reference.py`); an answer of `get_reference` has at most 10 000 bytes (`tests/platform/guest/mcp_tools/test_get_reference.py`).
- Generated context block (`agent_guest.harness.render`): the facts of the task (`context_markdown`: org, workgroup
  and task with their IDs, task owner, rights, subagent limits, the owner's GitHub connection), the lines the runner
  adds, and `## Session` with the IDs of the session and its task, the parent session of a subagent, the model and
  the resource limits; a restarted session also reads there to fetch the history with `get_task_messages`.
  It lists no tool: each offered tool carries its own description and schema.
- Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), step P4): the
  owner's personal rules below and the GitHub login line of the context block ("connected as …") are opened by the
  central executor and handed to the guest sealed to its boot key; a runner device of the platform no longer opens the
  owner's `personal_rules` or `github` record (a guest without a boot key keeps today's path until its VM moves).
  The
  text below describes the state built today.
- Personal rules of the task owner (ADR-344, rule E-48): the request amender `rules.personal` opens the owner's
  `personal_rules` credential record (cached, else fetched once within 0.5 s) for every session start – main session,
  subagent, restart – and sends the text as `harness.personal_rules` (guest 0.17.0 and later); the guest renders it
  verbatim as the last block of the harness file under `# Personal rules of the task owner`, after every block of the
  platform.
  An older guest gets it quoted (`  > `) at the end of the context block, left out when the block would pass
  its 65 536 characters.
  Rules that do not open or are outside the contract start the session without them (fact line
  `runner.rules unusable … reason=…`, never the text).
  They are no fact lines: a resumed conversation keeps the rules
  of its first start.
  `RULES.md` says they apply to the whole session and never lift a rule of the harness.
- Organization skills (ADR-433, rule E-68): the inbox consumer `skills.settings` keeps the newest verified
  `settings.skills` event per organization and `ref` (`runner.skill_settings`, migration `0076_skill_settings`; an event
  without a valid `ref` is refused like every inbound check, one whose body is outside the contract is audited the same
  way and kept, so the start fails `settings_unreadable` instead of using an older setting; the migration pulls the
  organization scopes once more from their start, for the settings an older runner skipped).
  The request amender `skills.org` (`on_resume`) runs at
  every start and resume: the source of the session's workgroup (its override, else the organization's source; none:
  nothing is added); the guest must have the change `ADR-433-skills`; the source is pinned (`GET /repos/{repo}/commits/{ref}`)
  with the task owner's own GitHub connection, only while the owner writes in the session's workgroup and released it
  to it (`credentials.acting.opened_for_start`, KONZEPT E-72 point 1B; else `github_not_connected`), the listed skill
  directories
  are read and checked (`agent_runner/skills/manifest.py`) and kept per commit in `<runner home>/skill-sets/`, and
  the set goes as `harness.skills` to the guest, which installs it for root alone at `/srv/sessions/<id>/skills`, for
  every agent program, and puts the name and the description of every skill, one line each, into the harness file under
  `# Organization skills`, before the personal rules (at most 16 Ki characters per set).
  The session reads the `SKILL.md` and the other files with the tool `read_skill`, which control answers from the
  installed set (api.sock op `skill.read`); the sandbox still denies the `Skill` tool and reads below the home.
  A resumed or restored conversation that knows another set is told in its session notice what changed, or the whole
  list when what it knows is unknown (`sessions.notice_keys`, `harness.skills_notice`).
  A guest without the change `ADR-433-on-demand` pastes every `SKILL.md` instead; a set over its bounds is
  `guest_outdated` for it.
  The runner runs the guest's own check before
  it sends a set (`manifest.fits_guest`) and tries a `source_unreachable` load again after 5 s and 20 s, all within 480 s (below the watchdog's 600 s
  for `vm_ready`).
  Every start records the sealed `session.status` `skills` and the outbox audit
  `session.skills`; a failure fails the start `skills_unavailable`.
- Rendered by control into `/run/agent-guest/harness/<session_id>.md` (root, 0444) = `agent_guest.harness.rules_text` (RULES.md, operations, topics) + context;
  `harness_version` (sha256 over RULES.md and every file of the reference, ADR-2944) journaled in `session.state` and stored at the hub transition reason.
  Placed via `--append-system-prompt-file` (top-level system prompt; Spike C: mid-conversation system messages
  are rewritten by OpenRouter).
- The harness file reaches the model only when a conversation starts fresh.
  Claude Code (2.1.330) keeps the system
  prompt of a conversation in its transcript and reuses it on `--resume`, ignoring a new
  `--append-system-prompt-file` (KOR-33 E2E): a resumed or restored conversation still sees the facts of its first
  start (platform session ID, task title, ...).
  What changed reaches it as a **session notice** instead: control
  keeps, in the session's root-only meta file, the fact lines the conversation knows (`harness.fact_lines`: the
  lines of the context block and of the session block) and a pending notice.
  A fresh start knows the current facts.
  A restore (or a resume into a new sandbox) knows nothing certain: its notice is the runner's `restore.note` (else a
  fixed sentence) plus every current fact line.
  A resume of the sandbox's own conversation (suspend → resume on the
  same VM) keeps what it knows; when a fact line changed, its notice is a fixed sentence plus the changed lines only,
  otherwise there is none.
  The notice (`agent.dfx.swiss session notice: <sentence>` and, after a blank line,
  `Current facts of this session (they replace the ones in your instructions):` with the lines) is handed out once
  by the api.sock op `session.notice` (§5.5) and its facts become known; the meta file is replaced atomically, so a
  restart of the control process neither loses nor repeats it.
  The conversation's history is never replaced.
  A notice holds at most 5 000 characters: Claude Code adds at most 10 000 of a hook's context, which the sender line,
  the draft pull request notice, the waiting instruction and a ping notice of the same answer share.
  What does not fit follows in the next hook answers, each a notice of its own; the one before says so, and a fact line
  of over 4 000 characters is told in pieces.
  The meta file says what the conversation was last told and is renewed with every notice handed out: a resume with the
  same facts goes on with what is still untold, also within a long line, and a fact that differs from what was last told
  is told, also one that returned to an older value.
  When a new start comes between two notices, unchanged facts of the older start may be told once more.
  A program without hooks gets all of them with its first prompt.
  When the organization's skills changed (ADR-433 section 4), the first notice names the new and changed ones with their
  descriptions and the removed ones, and the meta file, which keeps one digest per known skill, records them with it.
  Room for the two fixed sentences of this part - the first one, and the one that asks to list the set when a skill is
  left out - is reserved before the facts; the part takes what the facts leave, at most 3 000 characters.
- Rules that changed since the conversation began ([ADR-3132](../adr/3132-a-resumed-conversation-gets-the-current-session-rules.md), `agent_guest.rules_notice`) reach it through the same notice, once per change.
  The rules are `RULES.md` as the session reads it with its operation types and the index of its topics (`agent_guest.harness.rules_text`), without the generated context, the skills and the personal rules.
  - The meta file keeps one digest per section, and one of their order, of the rules in the system prompt and of the rules told last.
    A fresh start knows the current rules; a restore, a resume into a new sandbox and an old meta file know none.
  - The whole text goes out in parts of at most 5 000 characters with their head, one per decorated hook answer, whole sections where they fit.
    They wait for the last notice of the facts; the first part joins it when both fit 5 000 characters, else it comes with the next answer.
    The rules are known only once the last part went out: the hook confirms each part (`session.notice_told`) after its answer was written, one is out at a time, and a part without a confirmation goes out again after 15 seconds.
    A hand-over that other rules cut short makes the conversation get the current ones whole, also when it knew them before.
  - Rules above 24 000 bytes are never handed over: the notice then says that the rules of the instructions may be out of date and names the sections that differ, when they are known and fit.
  - After a compaction (`PostCompact`) a conversation whose system prompt holds other rules gets them again.
  - Codex gets all of them in front of the first prompt after which they fit its limit (`codex_stdio.MAX_PROMPT`), which holds the longest prompt of the platform.
    The third one resumes no conversation.

## 9. Pings (ADR-020)

- Sources: hub `ping` hint and the durable `pings` list of `GET /v1/device/state` (hub table `session_ping`; whiteboard entry with notification, and the end of a step the session's task waits for, ADR-4685), runner-internal `subagent.finished`,
  `operation.finished` (operation finished after the MCP call returned `pending`).
- Runner → `POST /v1/sessions/{id}/pings` for every active session in scope (org level: all sessions of that org
  on this device; wg level: of the wg; task level: of the task).
  Content-free: kind, level, IDs only.
- Guest stores the ping (`ping` table).
  Delivery: on the next response to `PreToolUse`, `PostToolUse` or
  `UserPromptSubmit` of that session, the api adds the `additionalContext` notice of `03-api.md` §8.2 (once per
  pending batch) and on `get_notifications` returns the list and marks delivered.
  The ping itself is never typed
  into the TUI and a working session is never interrupted; an idle main session is woken (Wake, below), any other
  idle session sees the notice with its next prompt.
- Wake (`pings/wake.py`): an undelivered `subagent.finished` or `operation.finished` ping of a main session (depth 0)
  that is `idle` or `suspended` wakes it while the ping is younger than an hour, no instruction of a person waits for
  the session and no credit or model pause holds it: the session gets "A turn of your subagent {id} ended.
  Read its
  answer with get_subagent_result and continue." or "Operation {id} finished.
  Read its result with get_operation and
  continue.", with the sender line `speaker.PLATFORM_WAIT` and the acting user of its last turn.
  The `whiteboard.entry` ping of an open step the session recorded with `person.request` before #3282 wakes it the same way once the person closed the step (ADR-2911); an entry on the step's whiteboard alone wakes nobody.
  The candidates are
  the `runner.ping` rows themselves; the wake is stored as a prompt of the platform (`runner.platform_prompt`, cause
  `wait`, runner migration `20261210102738_wait_wake`, stable ID per ping) only right before it is handed to the
  guest, so a row exists only for an attempted wake.
  The notifier hands it over at once only to an `idle` session; a `suspended` one
  is resumed by the next reconcile run (step `pings`, 30 s), so the subagent controller and the operation pipeline
  never wait for a resume.
  A wake not handed over is tried again by each reconcile run while its ping is young; then
  the ping stays the fallback.
  No wake for a subagent session (it waits with `wait_seconds`), an operation of the class
  `ask` (the person's answer is a prompt), an operation a working mode's driver wakes for itself, or the end of a
  child whose VM moved (stored with `runner.ping.wake` false).
  Nor where the hub's turn rules of a mode on for the task say so (`runner.task_mode.turns` from the section
  `task_modes`, `agent_hub.coordinator.turns`, ADR-1417 addendum of 2026-12-21): the end of an operation the hub names
  in `quiet_operations`, and with `wake_on_stopped_child` false the end of a child the session stopped itself; such a
  pending answer names no `wake` either.
  A task for which the machine drives no open pull request with a change gets no turn rules (ADR-1417 addenda "The hand-back" and "An early stop no job continues").
  A session so waits for a subagent or a pending
  operation by ending its turn instead of asking again; `get_operation` and `get_subagent_result` wait 30 s when the
  call gives no `wait_seconds`.
  The answers it waits with say so (`pings/note.py`, contract change WAKE-NOTE): a
  `pending` answer of `get_operation` and an answer of `get_subagent_result` while the child's turn waits or runs carry
  `wake`, one sentence that the session gets a prompt when it is done and, with nothing else to do, ends its turn
  instead of asking again - only for a main session and its own operation (`operation.finished` goes to the session
  that requested it), not for a duplicate whose original still runs (no notice of its own), not for an operation of
  the class `ask`, and only for a guest with the change.
  No rule and no refusal: a session may still ask.
  Every end wakes: a child that fails, is cancelled
  or times out pings like a turn's end (§13), a failed or expired operation is final like a successful one (§12 step
  7), a ping survives a runner restart in `runner.ping` and the next reconcile run hands its wake over, and the
  pipeline sends the notice before it marks the answer answered, so a restart in between sends it again.
  This wake
  needs nothing of the hub.
  The hub lists the same end in `pings` as well, with the ID of the runner's own ping, so the device stores and wakes once; for a session that ended, or a step the hub ended itself, that listed ping is the only one (ADR-4685).
  The end of a subagent's turn nobody told the hub lists under an ID of its own, since it cannot read the instruction the runner's ID comes from.
  When the device knows that instruction, the listed end takes the runner's own ping (`pings/same_end.py`, `runner.ping.hub_id`), which may wake the session again for an hour; both IDs are acknowledged with the delivery, at once when the session saw the ping before.
  When the hub's ping was stored first, after the end of that turn, the device makes no second one.
- Delivery journaled (`ping.delivered`) and audited (`ping.delivered`) for every ping; for a hub ping the audit also
  marks the hub `session_ping` row delivered; a ping only the runner made has no hub row (KOR-07).
  The accepted wake prompt of a ping delivers that ping as well, `via` `hook` (`pings/session_state.py`, ADR-4685): the guest reports only a ping it holds, and after a move or a resume it may not hold this one.
  Never via `Stop` (a `Stop` hook answer with context would force the session to continue).

## 10. Model access (ADR-010, ADR-025, ADR-081)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)): a runner device of
> the platform holds no provider credential; the gateway's upstream becomes the central model relay, and selection,
> quota measurement, renewal and the operator pool run in the central executor.
> Devices of an organization keep
> today's model provisioning until open decision D-538-1 (ADR-538 §3, §6).
> This section describes the state built
> today until the packages P2–P6 of ADR-538 change it (open deviation in [KONZEPT part D](../KONZEPT.md#d-offen)).

### 10.1 Selection

**The hub decides** (KONZEPT [E-73](../KONZEPT.md#e-73),
[ADR-818](../adr/818-the-hub-chooses-the-subscription-of-a-session.md) §5 to §7, §10).
The runner selects nothing:
it holds no walk over the access kinds, no order between them, no crossing rule, no ranking of subscriptions, no
estimate, no limit of an access and no fallback (`tests/platform/test_runner_decides_nothing.py` keeps them out of
`src/agent_runner`).
Every session entry of a hub whose device state announces `subscriptions.api >= 6` carries its
**access order** (`sessions[].access`; for a child that starts before a device state lists it, `child_access` of the
registration answer of its `subagent.request`), and `agent_runner.model.ordered` carries it out.
The runner announces
the feature `model.access_order`.

- **A hub that sends no orders** (`subscriptions.api` below 6, or an entry without `access`; ADR-818 §7): the runner
  starts, resumes and continues no session on a model access - the session fails with the visible reason
  `access_order_missing` - and a session that already runs keeps what its gateway holds (a session whose
  gateway holds a further subscription - the installed holder, the confirmed stamp or the holder its row keeps, never
  the binding alone - keeps the token while the hub's list still names that subscription for it, its record is
  opened without an order only to check its sealed use, and it loses the token when the list no longer releases it
  for the session's organization, ADR-788 §4; one still bound to a token file loses that access at once, ADR-538 §5a).
  There is no silent fallback to a
  resolution of its own.

- **Start, resume, continuation** (`ordered.attempt`; `ordered.resolve` for a start): exactly the ordered access is provisioned - the owner's own
  record of the kind, the further subscription `subscription_id`, or DFX
  access - after the runner's own check: an own record opens on this device; for a further subscription the
  ordered record is opened (`operator.refresh_shared` opens the ordered records and, only to check their sealed use
  while a gateway may hold their token, the records its live sessions are bound to and those a session's row keeps
  as its installed holder, `operator._installed`; it opens no other listed record),
  its row of
  `subscriptions.shared` names the organization the session is served for, its sealed use allows it, the record
  verifies and its token is current; an order for a token file (`source: file`, only of a hub from before 2026-12-27) is refused with
  `access_refused` and the reason `missing`; the catalog of the access serves the session's model; and a start or resume on DFX access is
  refused (`logs_read`) once the session's task has read production logs - the hub's mark `logs_read` or a query of
  the task on this device -, and is first claimed at the hub while it sends `outside_claims` (`ordered.outside`,
  `loki.claims`, ADR-775 §3: a refused claim is `logs_read`, an unanswered one tries the start again,
  `claim_unanswered`).
  For a session of an admin's private organization the organizations it is served for are those of "Further
  subscriptions" below (ADR-1907).
  A failed check provisions nothing, is
  reported once as the outbox item `access_refused {session_id, seq, reason}`, and no other access is taken in its
  place: the session takes the hub's next order for up to 90 s (the hub decides again at once, and with its job
  `models.access_review` within 60 s when that decision failed), at most three orders - the third refusal is not
  waited on -, then fails with `model_access_unavailable`.
  **That time never passes inside the reconcile engine**,
  where no new device state - the only thing that brings the next order - can arrive: one try answers at once
  (`ordered.attempt`, `Pending`); a start tries again in the session's own task (`ordered.resolve`, every 0.2 s), and
  a resume - which the steps `model_fallback` and `billing` run - answers `retry` before anything went to the guest
  (`resume_deferred ... reason=order_pending`), puts a session it took out of `suspended` back to `suspended` (so
  every caller that resumes suspended sessions - also the continuation after a rate limit and the conflict watch -
  tries it again), keeps an open pause open and is tried again by the next run with the order the device state
  names then.
  A session without an order starts on no model access and fails with
  `access_order_missing`; an order without an access fails it with the hub's reason.
  An order with a wait starts a
  main session on the named access and records its pause with the hub's `until` and `dfx_choice` (§10.7).
- **Running sessions** (`model.gateways.ordered_target`, `model.fallback`): a new order of the same kind is
  provisioned in place (the model stays); another kind interrupts, suspends and resumes the session on the ordered
  access; an order without an access, and an ordered access the check refuses, are withdrawn at once - the gateway
  never keeps the token of a subscription the order no longer names.
  A subagent is never suspended for its access
  (§10.7): its gateway keeps the access while its order waits without one, takes another kind of the same upstream
  in place, and loses its access only for an order that cannot be carried out in place.
  The runner moves no session
  to another entry by itself.
- **Observations** (`model.orders.observed`): what the gateway observed of a request (`401`, `403`, `429`, `402`, a
  model not in the plan) goes to the hub as `access_observation` under the `seq` of the order the gateway holds; the
  runner marks nothing (no block, no deferral, no streak).
  A record the gateway answered itself (`gateway_refusal`, §10.2) is no observation and goes to the hub as no `access_observation`.
- **Moves, waits and their reports** (ADR-818 §6, step 4): the hub decides them and writes the session's wait and
  the audit `session.model_switched` itself.
  The runner sends no model-quota `session_wait` and no
  `session.model_switched`.
  The continuation sentence of a pause (§10.7) is rendered from the order's
  `cause.former` and nothing else: "used up until <time>" with the release time the hub names, the removal sentence
  when the hub says the owner's record was removed, else the neutral sentence; the continued turn keeps the acting
  user of the interrupted one.
  A main session whose access the provider refused (§10.7) is no longer renewed in
  place once its order names another access, a wait or none: the refusal is settled and the order carried out.

What stays on the runner is execution, its own check, measurement and reporting:

- **The order of the kinds, the crossing rules and the choice within the organization's subscriptions** are the
  hub's (`agent_hub.models.access`, 03-api.md `sessions[].access`): own subscription → own API key → the
  organization's subscriptions → DFX platform access, the owner's preference, `fallback` and the task's
  `model_consent`, the hosted orchestrator's organization, and among the organization's subscriptions the one
  the rule of [KONZEPT E-73](../KONZEPT.md#e-73) names.
  The runner reads none of these inputs for a decision; `sessions[].fallback` and
  `sessions[].model_consent` of the device state are not read any more.
- **The operator's pool** (`model.operator`): the operator's further subscriptions with `use: pool`, entries of the next point.
  An organization may use it exactly when the verified platform log grants it (`org_operator_subscriptions`, ADR-079); no setting of the device grants anything.
  A token file on a device is no subscription and no access since 2026-12-27 (ADR-538 §5a): the runner reads, measures and reports none and deletes none.
- **Further subscriptions** (KOR-69, ADR-090 §3, ADR-788): the entries `sub-<record ID>` of `subscriptions.shared`.
  Only the records an access order of this device names, the records its live sessions are bound to and the records
  a session's row keeps as its installed holder (`runner.session.held_holder`, `operator._installed`) are fetched and
  opened; a listed record nobody is ordered onto, bound to or holds is never opened.
  A bound or held record is
  opened also without an order (a hub that sends none, a subagent whose order waits without an access): the
  session's gateway may hold its token, and only the opened record says whether its sealed use still allows the
  session's organization.
  A binding is written before a delivery and proves no completed change: what the gateway holds is decided by the
  installed holder (`model.gateways.holding`), and the binding only adds a record to open.
  The ordered record is used only when its row's `orgs` names an organization the session is
  served for (its own; for the hosted orchestrator one of its owner, `model.hosted.served_for`) and the record's
  **sealed** `use` allows it as well (`orgs` names it, or `pool` while the owner holds the platform role `operator`
  and the organization may use the operator's pool); a record without a token or a use, one that does not verify and
  one whose token expired are refused (`access_refused`).
  While the device state names `subscriptions.admin_private`, a session of an admin's private organization is also
  served for each organization of this device's verified logs where the private organization's only user is an
  active admin (`model.hosted.admin_orgs`, ADR-1907).
  The runner announces this as `model.admin_private`; the hub sends such an order only to a device that announced it
  and, for a device of the central relay, only while every central executor of the relay announced it as well.
  A session whose entry is no longer released for its
  organization on this device (also when the device lost the owner's key eligibility, so its row is gone) never
  keeps its token: the access is withdrawn at once (ADR-788 §4), and what the session runs on next is the hub's
  order; a list holding a row the runner cannot read is no complete projection and neither ends nor revokes an entry
  it does not name.
  The pool is made once the desired state lists a shared subscription (`model.operator.ensure`).
- **Model** (`model.selection.choose_model`): the `model_id_pref` of the session's entry (a child's requested model -
  its own `model_id`, or the base's `review2_model` the hub put in its place, ADR-1882 amendment of 2026-12-23, or
  the executor model the hub chose for a subagent of an orchestrator task at any depth whose
  request named no model, ADR-1012 §4 -, else the
  task's model, else for a
  child whose parent runs on another device its parent's model (§13, ADR-631 §7), else the owner's `model_id`) if the
  catalog allows it for the ordered access kind, else the catalog default (`platform`:
  `deepseek/deepseek-v4.1-flash-1017`; API key/subscription: Claude Code default, no `--model`).
  A required model
  (the task's, `model_required`, or a subagent's own, §10.7) is never replaced by the default: an ordered access
  whose catalog does not serve it is refused by the check (`model_not_served`).
  Access kind and model are reported
  in `session_transition`.
  A field left out there means "unchanged".
  Once the model step ran, a session on its program's default model reports `model_id: null`, and one whose golden image
  names no version of its program `agent_version: null`: "none any more", so the hub drops the model or version it
  kept (`sessions.records.transition_body`).
  The runner sends null only while the newest device state says `transition_resets: true`
  (`SyncRuntime.take`); an older hub refuses a transition with a null as a whole (`request_invalid`), so it gets the
  field left out and keeps the former value.
- **A removed own record** (§2.6): when the owner removed the record a session runs on, the runner withdraws its
  token from the gateway at once, before any order of the hub arrives.
  This is a security property of the device and
  no choice: the runner never picks a replacement.
  What the session runs on next is the hub's order (§10.7).
- **One model and provider family per session** (ADR-791, ADR-818 §11): a session is bound to one provider family -
  `claude` (the owner's own subscription and API key, the organization's subscriptions) or `openrouter` (`platform`) -
  and to one model for its lifetime.
  The hub binds it with its decision and orders only accesses of that family
  (`binding` of the device state); the runner chooses nothing here either.
  It reads a bound session with the model
  of its binding as its required model, whatever the entry's own fields say (`sessions.desired.parse`), and keeps the
  hub's binding with the session (`runner.session.bound_family`/`bound_model_id`, runner migration
  `0078_session_model_binding`; `model.access.remember` - it binds nothing itself).
  What stays on the runner is its
  own check of what it serves: an ordered access of another family than the binding is refused like any order the check
  refuses (`model.access.serves`), and a session served across families - a binding of another family than the
  session's access, a binding to a model of the other family, or a `400` of its gateway for a model of the other
  family (`model.usage`) - fails `model_not_allowed` and its guest session is stopped, also while it is `suspended`
  (`model.gateways.misbound`, run before every renewal); a model of its own family that this device's catalog does
  not list is no such case.
  A prompt then starts the task again in a new session with its own binding: no checkpoint
  of the crossed session is offered (`context_refused` with the reason `model_family`,
  `agent_hub.contexts.start_failures.conversation`), and the runner starts a new conversation at once, reporting the
  fallback reason `model_family_changed` (`contexts.restore`), unless a newer cached checkpoint of a healthy source
  is there, which it restores as after a failed start.
  The device that ended the session - every failure with
  `model_not_allowed` (`sessions.events.fail`) - marks it (`runner.session.model_crossed`) and restores no cached
  checkpoint of it in any case; the same for a cached checkpoint of a session from before the binding that ran a
  model of the other family than its access.
  A checkpoint whose conversation is of another family than the restoring
  session's binding (`context.family` of the hub, else the family of its session on this device) is not restored
  either: a new conversation with `model_family_changed`.

### 10.2 Gateway (`/model/…` in `agent-guest-api`)

- Accepts only the session token (header `Authorization: Bearer` or `x-api-key`), maps to the session's
  provisioned credential; strips `authorization`, `x-api-key`, `host`, `content-length`, `connection`,
  `accept-encoding`; adds per kind: `anthropic_api_key` → `x-api-key: <key>`; `platform`/OpenRouter →
  `Authorization: Bearer <key>`; `claude_subscription` → `Authorization: Bearer <token>` and appends
  `oauth-2025-04-20` to `anthropic-beta`.
  Upstream base from the credential provisioning (§1.3 upstream URLs).
- Routes: `POST /model/v1/messages`, `POST /model/v1/messages/count_tokens`, `HEAD|GET /model/api/hello` (local
  200).
  Anything else → 404 + `guest.error gateway_route`.
- Operator subscription: the session is bound to its entry of the pool, `sub-<record ID>` (`runner.operator_binding`), not to a value.
  The gateway runs in the guest, so the runner provisions the entry's current token again
  whenever the record's version changes (daemon task `operator_subscriptions`, every 2 s,
  and the reconcile step `model`); a renewed token never ends the session.
  The binding records what was
  carried out (the session's usage names the subscription that served it); nothing is decided with it.
  The upstream
  status of the gateway's `usage` records feeds no pool: `401`, `403`, `429`, `402` and a model not in the plan go
  to the hub as `access_observation` (§10.1), and the hub blocks, defers and marks the access used up
  (`hub.access_limit`: the 60 s grace after a provisioning, one session against at most one subscription per 10 min,
  the deferral of 300 s for new placements only; ADR-818 §6).
  A `429` carries the provider's `Retry-After` of the
  record (`retry_after`) to a hub with `model_fallback.api` ≥ 4: a wait longer than the hub's streak window marks the
  access used up until it ends, so the next continuation runs on the next access at once (FIX-02, 2026-12-11).
  A record the gateway answered itself (`gateway_refusal`, below) goes to the hub as no `access_observation`.
  The runner moves no session to another file; the
  session's next order does.
- No credential (it is memory only in `agent-guest-api`; a restart loses it): journal `guest.error
  credential_missing` and hold the request without a model slot, polling every 0.2 s, until the runner provisions
  again (it ignores reports within 10 s of its last provisioning), at most 22 s and only while the session is active;
  then 503 `api_error`.
  One request per session waits and repeats the report every 10.5 s; at most 4 requests of a
  session wait, a further one is answered 503 at once (KOR-09).
- Checks: `model` in the catalog allow-list for the access kind (else 400 `model_not_allowed` in Anthropic error
  shape); daily platform budget of the provisioning (`budget {usd_per_day,spent_usd,journal_through?}`) → 429
  `budget_exceeded` once `spent_usd` plus the cost observed since the provisioning reaches `usd_per_day`.
  `spent_usd`
  = the hub's `spent_today_by_org` plus the cost of this device's platform `usage` outbox items above
  `last_origin_seq`, never lower within a hub day; `journal_through` = the VM's journal cursor, read after those items.
  A renewal carries `max(own charges journaled above journal_through, old spent + observed − new spent)`; a new day or
  no budget clears it (KOR-03, KOR-10).
- Streams responses unchanged (`read1` 64 KiB); parses SSE `message_start`/`message_delta` for usage and, for
  OpenRouter, `usage.cost` and `provider`; non-stream JSON `usage`.
  Writes journal `usage` per request.
  When the
  session stops reading a `platform` answer, the gateway reads the rest of it from the provider for its usage and
  cost, so the request is charged against the budget and recorded however the session consumed it (the provider
  finishes that answer instead of stopping it).
  The request keeps its model-request slot until the answer ended,
  also while the rest is read on, and its `usage` record is taken also when the session stopped meanwhile.
  An answer on a person's own subscription or key is not read on when the session stops reading it, for Claude Code and Codex alike: the budget is not charged for it, and reading on would use up the quota or the money of a person who just stopped it, for a count alone.
  An
  error
  answer of the provider whose message says the subscription does not cover the requested model ("Usage credits are
  required for this model", "not included in your plan", …) adds `refusal: "model_not_in_plan"` (HOT-26, §10.7).
  An
  error answer with a provider's `Retry-After` of whole seconds adds them as `retry_after` (FIX-02 amendment
  2026-12-11, guest change `RETRY-AFTER`): the continuation of the turn it ends is not due before that time
  (`model.retry`, the section on model rate limits below).
  A request the gateway answered itself - a missing credential (`503`), the turn gate (`403`), a model outside the allow-list (`400`), the daily budget (`429`), a provider it could not reach (`502`) - adds `gateway_refusal: true` (guest change `OWN-REFUSAL`).
  `subscription_id` names the subscription record whose credential served the request (guest change `USAGE-SERVED-BY`, §6.2 "Served by").
  Its status is no answer of the provider: the runner sends no `access_observation` for it and brings no quota read forward (`model.orders.observation`, `model.usage`).
- OpenRouter provider allow-list (catalog `providers_allowed`, empty = any): a `provider` outside the list is
  recorded as audit `model.provider_outside_allowlist` (metadata) and counted; the request is not blocked
  (provider is only known after the response starts).
- Egress only from the `platform` UID (nftables §4.3).

### 10.2a The central model relay (ADR-538 §3 and §3a, step P3 part 2)

On a platform device whose hub names `relay` in `central.functions` (a valid central executor announced
`central.relay`) and whose runner announces `model.relay`, the gateway's upstream is the central model relay:

- **Runner** (`agent_runner.model.relay`): reports the boot key of every start and resume answer of a session
  (`relay_key`), provisions a session whose guest reported a boot key with the relay form of `PUT .../credential` from
  `sessions[].relay` (the sealed grant whose `boot_key` is the guest's current one) and builds no body with a secret
  for it; the guest's answer `200 {grant: "stale", boot_key}` reports the guest's new key and waits for the grant the
  hub lists next.
  A session without a grant for its current key gets no provisioning yet: its start waits for the
  hub's answer (at most 90 s, transport, then `model_access_unavailable`); a running session keeps what its gateway
  holds.
  The ordered access must serve the session's model (`ordered.model_of`; `access_refused` with
  `model_not_served` otherwise, as on the direct path).
  The usage records of a relayed session report nothing about
  its access (`model.usage`): only the relay reports what the provider answered.
  A guest without a boot key and every
  device of an organization keep the provisioning of §10.1 and §10.2 (ADR-538 §4, D-538-1).
- **Guest** (`agent_guest.relay_grant`, control process): opens the grant with the boot key of this start
  (`ControlContext.boot_key`, `BootKey.open(info, sealed)`, 04-crypto.md §4.15b) and hands the API process a
  credential with the upstream `<relay>/<wire>` and `Authorization: Bearer <token>`; the gateway keeps every check of
  §10.2 and injects no provider header for it.
  A seal its boot key cannot open is answered `200 {grant: "stale",
  boot_key}` - the runner keeps that key as a start answer's (`runner.session.boot_key`, `sessions.bootkey.reported`)
  and reports it -, a document that is not a grant of this session and grant ID `400 request_invalid`
  (`/relay/sealed`) (04-crypto.md §4.15d).
- **Central executor** (`agent_runner.relay`, settings `RELAY_LISTEN`, `RELAY_URL`): runs only while a central
  certificate in the desired state names the device and verifies under `PLATFORM_ROOT_KEY` (with step P2 the role
  check of `agent_runner.central.role`; no setting names the role); a runner with only the two settings never listens, opens no secret and issues no DFX key.
  It
  issues the grants the hub lists (`POST /v1/device/relay-grants`) - for a session listed without a grant or with one
  it does not hold -, ends those of sessions no longer listed to it and changes nothing while the desired state
  carries no list, resolves the credential of each session's current access order in every pass (after each desired
  state and every 30 s, never inside a request), checks the grant of every request, injects the credential per family,
  streams the answer unchanged - to a session with the header `x-agent-subscription-id`, the subscription record whose credential served the request, or `none` for an access without one (`relay.server`; one a provider sends is dropped) -, and reports `access_observation`, `access_refused` and the
  windows of the answers (`quota`) to the hub; its own refusals (an unknown or ended grant, a grant it cannot judge yet,
  a route, no access) are no observation.
  An unknown or ended grant is answered `401`, which a client takes as final.
  Until a complete pass has loaded the grants of the sessions and of the placed test runs since the start of the daemon, also while passes fail, a token the relay does not know is answered `503` (`not_loaded`) in the wire's error shape instead, which a client tries again.
  The same holds from the moment no certificate names the device any more until the next complete pass after one names it again, because losing the certificate ends no grant.
  A request without a bearer token is `401` at any time.
  A guest with the change `USAGE-SERVED-BY` keeps `x-agent-subscription-id` back from the program; the gateway of an older guest passes it on (a record ID, no secret).
  An answer to a placed test run never carries it, because the run's program calls the relay without a gateway.
  At most 256 connections at once (one more is answered `503`), every socket operation of a client
  bounded by 120 s. The settings `MODEL_UPSTREAM_ANTHROPIC` and `MODEL_UPSTREAM_OPENROUTER` are the central
  executor's.

**Placed test runs at the relay** ([ADR-2970](../adr/2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md), `agent_runner.relay.runs`).
The central executor also serves the test runs of `central.relay.runs`: it issues one grant per attempt (`runner.run_grant`), posts it to `POST /v1/device/run-relay-grants` and matches a request's token against both kinds of grants.
Its credential is resolved in every pass like a session's.
Each request of a run is checked against what the last pass resolved, with a refusal of its own that is no observation of the access:

- an unknown or ended grant is `401` (`503` while the relay has not loaded its grants, as above), a run without an access it can use `503`, a body without a listed model `400`, a used-up token limit `403` and a request beyond 4 at once `429`;
- the grant and the access are looked up again after the body arrived and once more when the provider is connected, before the first byte is sent; the credential that holds then is the one sent;
- the wire is the one of Claude Code (`anthropic-messages`), for the families `claude` and `openrouter`.

At the start of a pass a run the hub no longer lists, or lists with another key, leaves the relay, and one whose access changed is answered `503` until the new access is resolved.
Nothing that fails later in the pass brings either back, and the executor does this before it asks the hub for its secrets; a desired state that arrives while it waits for them is applied with the next round.
Right after that, and also before that request, it ends in its store every grant whose attempt the list does not name with its key, so a run that is listed again after a failed pass or a restart gets no access back.
When the store takes no write it keeps the withdrawal in memory and tries again; only an executor that ends before the store took it forgets it.
The tokens of an answer - input, output and both kinds of cache tokens - count against the limit.
A request that was sent counts in every case, and one whose usage stays unknown uses up the rest: no answer, one that broke off or cannot be read, a counter that is no count or too large, or a successful one that does not name its input tokens, or not its output tokens at its end.
The counters of the cache may be missing or null.
For a stream the end is its last `message_delta`, and its `message_stop` has to follow.
An error answer uses none, and neither does the route that counts tokens (`/v1/messages/count_tokens`).
A grant ends once the hub no longer lists its attempt, and 90 minutes after its issue in any case.
Every 2 seconds the executor writes the new usage of its runs as outbox items `run_usage`.
Each names the subscription record that served the requests (`subscription_id`) towards a hub that takes it (`subscriptions.run_usage_records`); the run itself is never told it.
The list price is taken for each request at its end, before the requests of an item are summed (§10.4); an item that could not be written keeps the summed price for the next try.
Before it serves a grant it books the whole limit as used in its store (`run_grant.used_tokens`), so no request waits for a write.
When it stops in order it refuses new requests of runs (`429`), writes the usage and puts the real count in the place of the booking for each run without a request under way.
After a crash, or for a request that still ran, the limit stays used up (`403`).
A failure of this part leaves the sessions of the relay as they are.

### 10.2b The direct path of the second agent program (owner decision of 2026-12-14)

Codex (`codex-app-server`, family `openai`) runs exactly like the first, and its credentials are
handled exactly like Claude Code's (ADR-1027 and ADR-538 as amended by PR-0).
Where the session's VM takes the
relay form (§10.2a) the central executor opens the same records (`relay.resolver.ExecutorResolver`): the owner's own
record for an order `own`, and for an order `shared` the `openai_subscription` record with exactly the ordered ID - an
organization's, or a person's released one under its sealed use like a Claude one (ADR-1882 as amended on 2026-12-27) -, only while the executor holds its owner's credential key (else `unreadable`, never another record
and never the owner's own); the executor's cache of the records follows the organization's change notice and list like that of every device that holds the organization's key
(`credentials.program_records.reread` and `reread_regularly`, §10.2b "An organization's records by ID"),
and the session keeps the label `subscription` (`model.ordered.label_of`).
For a session of an admin's private organization, while the device state names `subscriptions.admin_private`, the
record of an organization its owner is an active admin of by the opening device's verified logs serves as well, after
the session's own organization's and opened the same way with that organization's credential key (ADR-1907).
The direct form opens it the same way on the session's device (`model.ordered._program_org`, `_served_opened`).
Otherwise the runner provisions the direct form:

- **Records.**
  The owner's `openai_api_key` (`{key}`) and `openai_subscription` (`{token, refresh_token, account_id,
  expires_at, kind: "oauth_login"}`) are owner records under `CK`, opened like `anthropic_api_key` and
  `claude_subscription` (`model.provision.CREDENTIAL_KINDS` per family, `model.ordered._program_own`).
  A subscription record of either program whose body holds a `use` serves the owner's own sessions only when that use names the owner, on the direct path and at the relay; a null or malformed one names nobody.
  Without a `use` it serves them, but not a `claude_subscription` with a name or a note: that is a further one whose owner has not chosen its use, which is measured only.
  An `openai_subscription` with a name or a note and without a `use` still serves them, because such primary records are in use.
  Otherwise the order `own` is refused with `sealed_use` and no token leaves the device (`model.operator.serves_owner`); a mailbox changes nothing.
  The clients and the login on the device seal the `use` that names the owner with the first name or note of a primary record of either program.
  A record that did not serve them for its name or note alone is sealed with a `use` that names nobody when a client takes its last name and note.
  The organization's subscription of the family (ADR-1882 as amended on 2026-12-21 and 2026-12-23, an order `shared`
  with the record's ID) is opened on the direct path by a device that holds the organization's credential key, like the
  organization's first-program subscriptions (`model.ordered._program_org`): only exactly the ordered record ID, with
  the organization's key, else `unreadable`; never another record and never the owner's own in its place.
  A renewal under that order renews it in place (`model.gateways._ordered_entry`; the stamp names the organization).
  A switch away from another owner's record - an order of the owner's own record while the gateway holds the
  organization's - is a change of the installed owner and goes through the ordered provisioning
  (`model.gateways._ordered_entry`, `model.ordered.provide`): an own record that does not open is refused
  (`access_refused`, `unreadable`) and the organization's credential withdrawn, never kept.
  Without an order the renewal of the owner's own record never changes the installed owner
  (`model.gateways.owner_target`): the gateway keeps what it holds (ADR-818 §7), and a purge of the organization's
  record withdraws it.
  The stamp of such a provisioning names the record it was opened from (`model.access.Stamp.record`, the own path
  and the organization's alike, from the header of that very record, `credentials.cache.opened_header`): another
  record of the same owner at the same version - a login moved away and another one moved in, or a new login after a
  deletion, before this device renewed - is a new provisioning, never the one the gateway holds.
  The cache takes a verified record of another ID in the place of the cached one of the kind, also at a lower version,
  for a subscription of either kind and a GitHub connection (`credentials.cache.gives_way`; a missed `404` between
  them), and the
  device's reads and writes of one record at the hub run one after the other under one lock (`cache._fetch_lock`), so
  a late answer never brings the former record back and a purge never deletes a record cached after its read.
  A change of the holder (another owner, another record or another entry of the organization's pool - also the first
  program's switch between the own subscription and the pool -, `model.gateways.changes_holder`) whose credential the
  guest refuses or does not confirm withdraws the access at once (`credential_undelivered`): the former login never
  stays live; a guest that does not confirm the withdrawal either is never paused - the session fails, its guest stops.
  Without a stamp in the daemon (after its restart, or while a delivery that changed the holder is not confirmed) the
  holder the session's row keeps decides: `runner.session.held_holder` (runner migration
  `20261223180457_session_held_holder`, `model.access.keep_held`), as the pool's entry, or the owner with the
  record the guest holds, `owner:<owner>:<record>`, for both programs and every access kind, never a secret.
  A release before kept `owner:<owner>` without the record for the first program's family; such a row says nothing about the record and counts as the owner's record a delivery names (`model.access.same_holder`), until the guest took the next delivery and the row names its record.
  So a switch of a subagent in place between its owner's own subscription and API key changes the holder, as it always did for the second program: a refused or lost delivery withdraws the access.
  Every delivery - the start's, the resume's, a renewal, a reprovisioning - writes ahead
  (`model.access.before_delivery`): a delivery of the same holder and kind leaves it, one while the guest provably holds
  nothing (empty, after a withdrawal it took) keeps the new holder, and every other change keeps none known (NULL) and
  drops the gateway's stamp until the guest confirms it; once the guest took it, its holder is kept.
  So a lost answer, a stop of the daemon or a store failure between the delivery and its record never leaves the former
  holder named while the guest may hold the new one.
  Only a refusal the guest makes before it hands the credential over - `404 not_found` or `400 request_invalid` of
  `PUT /v1/sessions/{id}/credential` (`guestlink.errors.credential_not_taken`) - puts the former value back; a server
  error after the hand-off or an answer without a known code may have been taken.
  A `credential_missing` record proves nothing about what the guest holds now (it is reported more than once, and an
  old record may be handled after a later delivery): the reprovisioning keeps the holder the row names.
  A failed delivery of the holder the row names, or while it is empty, keeps the session and the next renewal tries
  again; a failed delivery of another holder and one while the holder is not known are withdrawn
  (`model.gateways._undelivered`).
  The same holder decides, without a stamp, which owner's record the gateway holds (`model.gateways.Holding.owner`):
  a renewal without an order keeps another owner's record or an unknown one (`KEEP`), an own order opens the own
  record as a start does and is refused when it does not open, and a purge withdraws the session from the owner its
  row names - an unknown holder from a purge of its owner or of its organization.
  A purge inside a refresh of the pool leaves every session to a task of its own, since a renewal waits for the pool under its session's lock.
  A purge left to a task of its own (a listener inside another session's renewal or a refresh of the pool) that fails before it decided its session stays as that session's obligation (`model.access.Provisions.purges`), because the cache deleted the record already and calls no listener for it again.
  The next renewal of all sessions decides it under the session's lock before that session's renewal, on the holder installed then, and drops it once decided (`model.gateways.retry_purges`, Review 2 of #2266, finding 9).
  Such a purge is bound to the record the installed stamp named when it was left (`Stamp.record`), so another record of the same owner, family and kind delivered before the decision is kept (Review 2 of #2375, finding 2).
  A purge left while the session's lock is held - a delivery of another record may be in flight, and the cache names no record it deleted - is bound to no record and decided on the holder alone (Review 2 of #2375 at 89988fd5, finding 1).
  A withdrawal that fails - of a purge, a renewal, a reprovisioning, an undelivered change of the holder or `withdraw` - takes the session's withdrawn mark back, so the retry and the renewal still decide the session (`model.gateways._withdraw_marked`, Review 2 of #2375, finding 1).
  It takes back only a mark it set, and a reprovisioning whose fetch withdrew the session meanwhile withdraws nothing more, as a renewal does (Review 2 of #2375 at 89988fd5, finding 2).
  The listener decides each session on its own: a decision that fails, also its unlocked check of the holder, is kept as that session's obligation bound to no record, and the next session is still decided or left to its task (`model.gateways.on_purge`, Review 2 of #2375 at f77e22bd, finding 1).
  A listener that cannot list the sessions keeps the purge for every session, and the next renewal of all sessions gives it to each session it keeps, fail-closed (`model.gateways.ANY_SESSION`).
  A withdrawal whose guest part went through keeps its store part - the holder `HELD_NONE` when the guest took it, then the pause or failure - as a pending transition from that moment on, before any store write, and keeps the mark until it is stored (`model.access.Provisions.transitions`, Review 2 of #2375 at d796df62, finding 2).
  The next renewal of all sessions stores it under the session's lock before it decides the kept purges, for every session the purge listener lists, also a `resuming` one, which it does not renew, and also when the gateway holds nothing any more; both writes are safe to repeat (`model.gateways.finish_withdrawal`, Review 2 of #2375 at f77e22bd, finding 2, and at d796df62, finding 1).
  A new provisioning of the session drops it, so it never reaches a guest provisioned after the withdrawal (`model.ordered._resolved`).
  An unknown holder (NULL: a session provisioned before this change) is withdrawn on a failed delivery as well, and a
  further family's session with it keeps its credential without an order until its next delivery - a one-time limit
  of the roll-out, which ends with the next delivery of each session.
  A reprovisioning after `credential_missing` that cannot deliver now (`KEEP`) while the holder is not known withdraws
  the access (`holder_unknown`, `model.gateways.reprovision`): a main session with an order is paused and its resume
  provisions under the start protocol, any other session fails `model_access_unavailable`; so the unknown state always
  ends - by a delivery or by that withdrawal (ADR-1882 amendment, Review 1 of #2334).
  The row keeps the access kind with the holder in the same statement (`runner.session.held_access`, runner migration
  `20261223201504_session_held_access`): a subagent's switch in place between `subscription` and `api_key` of the
  same owner keeps the holder and writes no known kind ahead, so a purge decides such a subagent without a stamp on
  both kinds of its gateway until the guest confirmed one (`model.gateways._kinds_now`).
  A start or resume installs nothing before its guest confirms: the stamp it resolved is only proposed
  (`model.access.Provisions.proposed`, `model.ordered._resolved`), published as installed once the delivery was
  confirmed and its holder kept, and dropped on every other exit; without a proposed stamp nothing is sent and the start
  fails `model_access_unavailable` (`sessions.start.Starter._provision`).
  The proposal lives only for its attempt (`model.access.attempt`): from the resolution through the delivery, every exit of a start, a set-up-again start or a resume - a failure before the guest session exists, a retry, a cancellation - leaves no proposal (Review 2 of #2349, finding 4).
  A binding to an entry of the organization's pool proves no delivery (an order writes it before its delivery): without an order the renewal renews the entry the gateway holds - the confirmed stamp's or the one the row keeps - and never delivers the bound entry on a guess (`model.gateways.Holding.entry`).
  The record of a shared entry a session's row keeps as its holder is opened by the pool's refresh whatever the binding says (`model.operator.refresh_shared`), so its sealed use is checked for the session's organization also after its binding was replaced or dropped (Review 2 of #2349, finding 2).
  A bound session without an order whose holder is not known is withdrawn only for a verified end: an ended release (`ENDED`) of the bound entry withdraws it for that cause; a grant taken back in the platform log ends the release.
  Otherwise it keeps what it holds (`bound_holder_unknown_kept`), since only an order of the hub or a verified end of a release takes an access away (owner decision on #2371, after Review 2 of #2349, finding 3).
  A subagent whose order waits tests the entry its gateway holds (the installed one, never the binding) for an ended release; one whose holder is not known tests the entry its binding names, or with only its origin on the pool the end of every release, and otherwise keeps what it holds (`model.gateways._waiting`).
  A daemon restarted without a pool makes the pool for the complete list of the desired state, also an empty one, when the session's row holds a shared entry or the store binds a session of unknown holder to one (`model.gateways._pool_evidence`, `model.operator.ensure`), so that list is evaluated against the held entry and never skipped (Review 2 of #2371, finding 1).
  A session whose row holds an entry of the pool is renewed as one holding that entry whatever its stored access kind says, since a switch in place whose delivery the guest took before the daemon stopped keeps the former kind in `model_access` (`model.gateways.target`, Review 2 of #2371 at 1b197332, finding 1).
  A session of unknown holder without a binding that was bound to an entry of the pool once (`runner.operator_origin`, which `unbind` keeps) may still hold an entry no check names, because an order that moved it off the pool unbound it and cleared its holder before a delivery that may never have completed (`model.operator.used_pool`, finding 2).
  It is withdrawn once the pool's complete list releases nothing for its organizations - a verified end of whatever entry it may hold (`model.operator.Pool.releases_nothing`, `model.gateways._origin_ended`) -, and otherwise keeps what it holds (`pool_holder_unknown_kept`).
  Without an order a session is renewed by the access kind its gateway holds - the confirmed stamp's, else the kind its row keeps with a known holder - and not by `model_access`, so a switch in place to the API key whose delivery the guest took before `taken` ran keeps the key (`model.gateways._held_session`, Review 2 of #2371 at 24fb8e53, finding 1).
  A known holder whose kind is not known (a switch of kind whose delivery was not confirmed, a withdrawal the guest took) or that names DFX access on another stored kind is kept without a delivery, and a reprovisioning of such a session withdraws it as `holder_unknown` (`model.gateways._unknown_holding`).
  A shared record whose new version was opened and verified but whose token expires within the margin is no entry and its token is offered to nobody, yet its verified sealed use stays, so an end of its release for the session's organization withdraws the session (`model.operator.Pool.lapsed`, finding 2).
  An expired token is never published into the pool, a record whose check fails leaves the pool the moment its check ends, and two refreshes of the shared subscriptions never overlap (`model.operator.Pool.refreshing`, Review 2 of #2371 at 2fa4fcf3, finding 3).
  A renewal of the owner's own record reuses the stamp the gateway holds only for the same access kind, so an order for the own subscription never keeps the API key of the same version live, nor the reverse (`model.gateways.owner_target`, finding 1).
  A desired state without a list of shared subscriptions (absent, not empty) is no evidence of an ended release: a session that holds or may hold an entry of the pool keeps it without an order, also on a daemon that cannot make a pool, and never gets the owner's own record in its place (`model.gateways._subscription_target`, `model.gateways._not_served`, finding 2).
  What the gateway of a session holds - its holder, its access kind, or that either is not known - is answered in one place (`model.gateways.holding`): the confirmed stamp, else the holder and kind the session's row keeps.
  The target selection, the renewal by the held kind, the reuse of the owner's stamp, the order's checks, a purge and a reprovisioning read only that answer (owner order on #2371 after Review 2 at 2fa4fcf3).
  A holder that may hold an entry of the pool while the evidence to decide on is missing (no pool can be made, no list of shared subscriptions) is kept without an order: neither replaced by the owner's record nor withdrawn (`pool_unknown_kept`).
  This holds on a running daemon that keeps its pool as well: an unknown holder that is bound, has only its origin on the pool or waits on an order without an access is kept while the list is absent and while a complete list still releases what it may hold, and only a verified end in a complete list withdraws it (Review 2 of #2371 at aadebc80, finding 1, and the owner's decision on #2371).
  A live session provisioned before its holder was kept gets it from the runner migration `20261224013500_session_held_holder_backfill`, which runs before the first renewal.
  It writes `entry:<file name>` for a session bound to an entry of the pool, and `owner:<owner ID>` on its stored kind for every other session of Claude Code with an owner, the evidence the renewal decided them on before.
  A session of a further program keeps no known holder and is kept as above (`model.gateways.owner_target`), so no running session is stopped by the upgrade.
  A filled holder is a guess, because a NULL row may also be one whose change of the holder was cut off by the write-ahead of a delivery (`model.access.before_delivery`), so the migration marks it (`runner.session.held_backfilled`, `model.access.backfilled`).
  A delivery or a withdrawal the guest took clears the mark, and a failed delivery of a holder still marked withdraws the access (`credential_undelivered`, `model.gateways._same_holder_kept`), as before the holder was kept (Review 1 of #2371 at 4315424a, finding 1).
  A renewal under an order whose access the gateway already holds by a confirmed stamp still makes the session's row follow that order once - its access kind, label and key - and keeps the order's `seq`, without delivering the credential again (`model.gateways.taken`, finding 2).
  A shared token is checked for its expiry again where it is handed out (`model.operator.Pool.current`, used by `bound_target` and `ordered.entry`), so a token that lapsed while the refresh read other records is never delivered, while the verified sealed use of its record stays for the release decision (finding 3).
  A token a renewal of this device hands over carries its end (`expires_at` of the renewal) into the pool under the same rule, so a renewed token that expires within the margin is published to nobody and the verified use of its record stays (`model.operator.renewed`, `model.gateways.hand_over`, Review 2 of #2371 at 016dd173, finding 1).
  The pool remembers for each record the highest version a hand-over brought (`model.operator.Pool.handed_over`), and no refresh publishes a lower version of that record, whether the handed-over token is usable or not; the verified use stays, and the mark goes once a record of at least that version was verified or a complete list no longer releases the record (Review 2 of #2371 at 3ef3e7ad).
  The mark also goes when the record was signed later than the login the renewal replaced (`Pool.handed_at`): it was removed and stored again, which begins at version 1.
  Another login of a record at the same version, which its signature tells, is opened and delivered to the running sessions as well, for both programs (`model.operator._turned`, `model.access.unchanged`).
  That holds for the owner's own record too: the stamp keeps the signature of the record it was opened from (`Stamp.signature`), and the renewal compares it with the cached one (`model.gateways.owner_target`).
  A hand-over is bound to the login its renewal was made of, by its time and signature: once another login took its place on this device, neither the pool nor a session changes (`model.gateways.hand_over`).
  A copy of a shared record this device knows a newer login of is read anew, and is no entry while the hub answers the former login (`model.operator._shared_entry`).
  The renewal of a bound session and the release test of a waiting subagent read the session's organizations before their refresh and decide on the refreshed pool without an await in between, so they never combine the list of one refresh with the entries of another (`model.gateways.bound_target`, `_release_ended`, Review 2 of #2371 at 3ddfc199, finding 1).
  A purge decides on the installed holder alone, so a matching or unknown holder is withdrawn despite a binding.
  A withdrawal or a purge that waited for the session's lock reads the session's row again under it
  (`model.gateways._current`): its credential and its stop reach the VM a resume moved the session to meanwhile.
  A resume whose session a withdrawal ended while the guest created its session (its login deleted meanwhile)
  delivers nothing: under the session's lock it checks the withdrawal first, stops the new guest session and keeps
  the cause `model_access_unavailable` (`prompts.resume.Resumer._withdrawn`).
  Under that lock it also reads whether the record its provisioning was opened from (`Stamp.record`) is still the one
  this device caches (`model.access.record_present`): a record purged after its opening - whose purge may have found
  the session without that stamp - fails the session with `model_access_unavailable`, and nothing is delivered.
  Every provisioning of an owner's own record names the record it opened from, for both programs and also for an API key (`Stamp.record`, the ID of `credentials.cache.opened_header`): exactly that record must still be cached.
  So a resume onto it from a pool entry, an empty holder or another access kind, whose purge the listener skips, never delivers a record purged while the guest created its session, also when another record of that kind was cached after the purge at any version (Review 2 of #2349, finding 1, and of #2365).
  An order of `platform` or of a shared API key is `order_invalid` as well, and so is one of a token file, which only a hub from before 2026-12-27 gives.
  A start makes no check of production logs: the family `openai` is a permitted provider family like the first
  program's (`provision.LOG_PROVIDERS`, ADR-775 §3 as amended on 2026-12-23); a family outside the list would make it
  (`outside`).
- **Program of the session.**
  Every provisioning keeps the program the session runs, a start or resume as well as a renewal that follows an order
  (`runner.session.agent_program`, migration `20261214074500_session_agent_program`, `model.access.remember`,
  `model.gateways.taken`); kept once, never replaced.
  The migration gives every session provisioned before it (`model_access` set) Claude Code: no device offered
  Codex before this release (its attack-suite gate is not passed).
  The read of production logs counts a
  session as inside only while that column names a program of a permitted provider family, the first or the second
  (`provision.LOG_PROGRAMS`, ADR-775 §3 as amended on 2026-12-23), whatever its access kind (`loki.reads.
  task_outside`; NULL - a session not provisioned yet, or a row written without a program - counts as outside); the
  hub's own check counts a task or session pinned to another family as outside (`agent_hub.loki.service.
  OTHER_PROVIDER`).
  The renewal and the withdrawal take the session's family from that column first, so a session the
  hub no longer lists is withdrawn with its own family's body (`model.gateways.family_of_session`).
- **Body.**
  `upstream_base_url` `https://api.openai.com` (API key) or `https://chatgpt.com/backend-api/codex` (login), fixed
  in the code (`config.PROGRAM_API_UPSTREAM`, `config.PROGRAM_SUBSCRIPTION_UPSTREAM`; no device setting, E-76),
  `Authorization: Bearer <key or access token>`, for the login `extra_headers` `chatgpt-account-id: <account>`,
  `wire: "openai-responses"`, `models_allowed` the hub's list of the family (`Desired.program`).
  The header and the
  backend are those the pinned program uses for such a login (openai/codex tag `rust-v0.166.0`:
  `codex-rs/model-provider/src/bearer_auth_provider.rs` lines 34-50, `codex-rs/model-provider-info/src/lib.rs` lines 85
  and 468-482, `codex-rs/codex-api/src/endpoint/responses.rs` line 67).
- **Gateway.**
  The guest takes a plaintext body of the family only with that `wire` (`agent_guest.relay`), keeps it in
  the API process's memory like the Claude credential and injects it only on the program's route
  `/model/openai/v1/responses` (`agent_guest.relay_gateway`): the program's `/v1/responses` goes to
  `<upstream>/v1/responses` (API key) or `<upstream>/responses` (login).
  The program authenticates with its session
  token alone (`codex_runtime.config_text`): the key and the login's token never enter its sandbox (the security
  exception of Claude Code's OAuth token, kept).
  Each direct request holds one of the VM's model-request slots of Claude Code's gateway until its answer
  ended (`529 overloaded` when none is free), a request that can make the agent act is forwarded only in a confirmed
  turn (`403 turn_unconfirmed`, journaled), and the provisioning's budget applies (`429 budget_exceeded`).
  The relay form of Codex passes the same checks in the gateway: the slot, the turn gate and the budget (`relay_gateway._gated`), as Claude Code's gateway keeps every check in both of its forms (ADR-538 §3a step 5).
  The relay checks the grant and the order on top (§10.2a), and a start in the relay form on an access of the family
  makes the check of production logs as on the direct path (`model.ordered._relay`).
- **Usage.**
  As Claude Code's gateway journals one `usage` record per forwarded request (§10.4,
  `gateway.Gateway._usage`), the direct path journals one per request from the Responses answer
  (`agent_guest.responses_usage`): `input_tokens` without the cached part, `cache_read_tokens`, `output_tokens`,
  `thinking_tokens` (reasoning), `status`, `refusal`, `retry_after`, `context_answered`.
  Both programs' meters read the form and the events of an answer by one rule (`agent_guest.answers`).
  Whether the answer is an event stream or JSON is read from the answer itself, never from its `Content-Type`; a UTF-8 byte order mark and white space before it are passed over.
  A line of an event stream ends at CR LF, CR or LF, and the `data` lines of one event are joined, wherever the answer is split.
  What the meter keeps is bounded before it is kept (`responses_usage.MAX_ANSWER_BYTES`, for Claude Code `gateway.MAX_USAGE_JSON` and `gateway.MAX_SSE_EVENT`): a JSON answer by all its bytes, an event by its data and the line being read, without line ends; what is above it is not read.
  White space before the first other byte counts the same way: in a stream each of its lines by the bound of an event, in JSON only with all bytes.
  Reading the usage never interrupts an answer of either program (`gateway.guarded`): should the meter fail, every byte still reaches the program and the record is still written with what was read before, else with zero tokens, and a line on the guest API's error output names the kind of the failure and nothing of the answer.
  A failure while such a request is charged or journaled, or while its connection is closed, does not end the answer either (`gateway.attempted`, `gateway.append_record`), and its model-request slot always comes back.
  An answer in the compaction window that was read and checked whole by then is passed on as well.
  The central relay reads a run's answer under the same guard, and a run whose meter failed counts as one whose usage is not known.
  The last event of a stream counts for both programs also when the answer ends without the empty line after it, as long as its data arrived whole.
  An answer in the compaction window whose reading fails, or that is JSON behind a byte order mark, is refused as one that cannot be read (§10.2).
  A stream without any event reaches either program empty, also in the compaction window: it holds nothing that could make the agent act.
  Checked with the pinned Claude Code 2.1.355: it asks again at once without streaming when it gets such a stream, and the compaction succeeds; after a `502` it only repeats the streaming request, so a compaction would be lost where the provider's streams stay empty.
  An answer without any byte counts as what the request asked for: empty in the window it is passed on for a stream and refused for JSON.
  The same holds in the window for a text that is neither JSON nor holds an event, such as an error page: it is refused for JSON, and for a stream the program gets an empty one and nothing of the text.
  A text whose last line has no end and holds more than white space, or an answer of only the first one or two bytes of a byte order mark, is refused for a stream too, because it may be cut off.
  That the provider's endpoint for a subscription login streams without naming one is inferred from reports of other projects, not captured in the platform's own traffic.
  The program then gets `text/event-stream` for an answered request, the form it asked for.
  An answered request whose usage the gateway could not read counts with zero tokens and leaves a line on the guest API's error output, with the answer's media type or that it named none (`content_type=absent`), and nothing else of the answer.
  The first answered request that came without a `Content-Type` since the API process started leaves a line of its own, also when its usage was read.
  Requests that end together leave one, and one that could not be written comes with the next such request.
  Decided difference to Claude Code: an answer broken off before its last event, by the program or by the provider's connection, counts with zero tokens, because the Responses wire names the usage only in that event.
  Claude Code's record keeps the input tokens, which its wire names in the first event.
  The missing tokens are never estimated.
  Neither the record nor the hub's `usage` item has a field for a usage that is not known, so the figures do not tell such a request from one that used nothing (a refused one).
  The session's context fill keeps its last figures (`model.usage`).
  An answer the direct path gives itself - `400 model_not_allowed`, `403 turn_unconfirmed`, `429 budget_exceeded`,
  `502 unavailable` for a provider it could not reach, `503 combination_unavailable` without a credential this route can use - is journaled with `gateway_refusal: true`
  (`relay_gateway._own_refusal`), as Claude Code's gateway marks every answer it gives itself
  (`gateway.Gateway._refuse`): the runner sends no `access_observation` for it and starts no quota read
  (`model.orders.observation`, `model.usage.handle`).
  The relay form of Codex journals the same `usage` record per request, its own answers with `gateway_refusal` (ADR-538 §3a step 7: the usage of a request for billing stays the guest's usage record).
  The relay reports only what the provider answered about the access (`access_observation`, `quota`) and never tokens, and the runner sends no `access_observation` of a relayed session (`model.usage.handle`, `model.relay.relayed`), so nothing counts twice.
  Known gap, issue #1398: the relay form of the relay-only program journals no usage, and the relay reports none either, so its requests are not counted; it also skips the slot, the turn gate and the budget.
  This breaks ADR-538 §3a steps 5 and 7 and is no rule: the fix needs a usage meter for that wire in the guest, then the same `relay_gateway._gated` path.
- **Renewal and withdrawal.**
  As for Claude Code (§2.6): a new record version is provisioned, a deleted record is
  withdrawn (the withdrawn body names the family's wire).
- **Login.**
  `program.login {kind: "openai_subscription"}` runs on the device the hub sends it to, like `claude.login`
  (`login.program_login`), on the devices where Claude Code's login runs, a central executor too (decision A
  of the ADR-1027 amendment: the login takes Claude Code's paths only): the program's device-code login
  (the pinned build at `<payload>/host/bin/codex`, an absolute path fixed in the code, `config.PROGRAM_LOGIN_ARGV`, no device setting) answers `authorize {url, user_code}`, the result is stored as the owner's record under `CK`
  (`PUT /v1/device/credentials/{owner}/openai_subscription`) - for a request that names an organization (an admin's
  `program login --org`, ADR-1882 as amended on 2026-12-21 and 2026-12-23), which the hub sends to a device that holds
  the organization's credential key (like the organization's `claude.login`), as the organization's record under that key
  (`PUT /v1/device/credentials/{org}/openai_subscription`) -, never in the central
  store; any other body fails
  `upstream_error`.
  The body takes the options of `claude.login` (§11.2, §11.3; ADR-1882 as amended on 2026-12-27): `mode` (`manual` without it), `email`, `account`, `extended`, `vnc`, `mailbox` (only `automatic` with `subscription_id`; kept in the record) and the follow-ups `{click}` and `{relay: true}`.
  With `mode: "automatic"` the automation of §11.3 confirms at the address in the person's place, enters the one-time code and consents until the program ends; where it cannot, the answer is `authorize {url, user_code, automation: "failed", reason?}` and the person confirms.
  A login the automation finished is stored only for the address it signed in with (`token_invalid` otherwise) and ends with `done {email}`.
  Every login whose automation ran, also one that ends only after that answer, is stored only for the address the request names, and without one only over a login of the same account (`token_invalid` otherwise).
  Where the automation could not run at all (`automation: "failed"`, `disabled`), the person alone confirms, and the login is stored for the account that person chose, as a manual one.
  Every runner of the release announces `login.program_options`; the hub offers `program_parallel` and `program_screen` only for a device that announced it and `login.program`.
- **Check.**
  `credential.check {kind: "openai_subscription"}` checks the owner's primary record with one `GET` of the usage endpoint (§10.6) and answers as for the Claude subscription (ADR-1882 as amended on 2026-12-27): 2xx `done {valid: true}`, a refusal of the login `done {valid: false}`, anything else `failed`.
  It reports no quota and renews and writes no login; clients send it only to a device of `program_parallel`.
  `model.login` stays only the central executor's (`central_models.handlers.model_login`).
  The program's command runs like Claude Code's login command, as a process of the device in a
  directory of its own; a login sandbox (§11.3) holds only the browser of the automation, for both programs.
  The program is never one of the device's own `PATH`: the installation downloads the build of the golden's pin
  (`images/versions.json` `codex`, tag `rust-v0.166.0`) for the device's system and architecture from the signed
  manifest (`fetch` entries `codex-darwin-arm64`, `codex-darwin-x86-64`, pinned in `scripts/macos-package/lock.json`),
  checks its SHA-256, installs the one binary into `<payload>/host/codex-<sha12>/codex` and links
  `<payload>/host/bin/codex` (`install.hosttools.ensure_program`), exactly like Claude Code for the host.
  The platform release (`scripts/release/runner_update.py` `program_login`) keeps it at the pin by the rule of Claude
  Code (`claude_code`): a stripped device (no login browser, rule E-62) without it gets none (`program=absent`), as
  a release never brings back what the strip of ADR-538 removed.
  The central executor's Linux arm64 host gets the lock's `linux-arm64` build the same way (the golden's musl tarball
  of `images/versions.json`, kept equal by a test) at the same path, and then announces `login.program`; the macOS
  package carries that entry in its manifest, but a Mac only ever installs its own build.
  `agent-runner doctor` checks it (`program_login_cli`: missing, not executable or failing `program_login_cli_missing`, but ok `stripped` when it is missing on a device without the login browser; its `--version` against the pin, as `login_cli`), and `hardware_only` names it (`program:codex`) while it is there,
  its link `host/bin/codex` or a build folder `host/codex-*` (the strip removes both, runner-installation.md §7 step 4).
  The runner announces the device feature `login.program` on its live channel (`Agent-Features`, `sync.ws.program_login_ready`) only while it offers the Claude logins too (`login_ready`), its login area handles `program.login` and that command resolves, with the same lookup as the doctor check (`login.relay.resolved`);
  it checks this at every connection and after every heartbeat, a central executor included, and the hub sends `program.login` only to a device that announced it.
  Every runner that knows this login announces `login.program_options`; without `login.program` beside it a login program is missing there, and the clients name that cause as for the Claude login (`login_cli_missing`, §11.2).
- **Renewal of the login.**
  One renewing party: the device the hub names in `quota_poll_owners` renews the login, a person's as
  an organization's (once a central executor is eligible for the owner only central executors are candidates, ADR-1892
  section 6 as amended, [KONZEPT E-95](../KONZEPT.md#e-95)),
  `renewal.RENEW_BEFORE_S` before it expires at the program's token endpoint (`config.PROGRAM_TOKEN_URL`, fixed in the
  code) with the program's grant, and only towards a hub
  with `subscriptions.api >= 7`, which accepts the write (no rotation without the write path).
  The provider rotates the refresh token, so the sealed next version is kept in `runner.credential_renewal` before it
  is written with `renewal: true` (`PUT /v1/device/credentials/{owner}/openai_subscription`); after a
  `version_conflict` the new tokens are merged into the current record only while it still holds the replaced refresh
  token or is the mark `relogin: "renewal_refused"` that directly replaced the renewed version, else a newer login or a logout won and the row goes
  (`quota.program_renewal`, the steps of `quota.renewal`).
  A stored version of an owner the device no longer measures is still written, as a Claude one (§10.6): the
  hub takes it from the device that wrote the stored version (03-api.md §4.16, `renewal.may_renew`).
- **An owner's records by ID (ADR-1882 as amended on 2026-12-24 for an organization and on 2026-12-27 for a person).**
  The owner's primary record stays in `runner.credential_cache`; every further one is kept by its ID in `runner.subscription_cache` (`credentials.program_records`).
  An order opens exactly the record it names, else `unreadable`, and a deleted record is withdrawn from the sessions that hold exactly it.
  `program.login` takes `subscription_id`, `name` and `note`, for an organization and for the sender alike; without `subscription_id` it writes the primary record.
  A login over a stored record, by its ID or the primary one, a person's too (PR-3381), keeps its `name`, `note`, `mailbox` and `use`, and for the same account its `email`; a record the device cannot open is replaced.
  The elected device also logs a record in again by itself (§11.7), an organization's and a person's, the primary one too.
  A person's records are listed towards a hub with `subscriptions.api >= 11`.
  **The sealed use, for both programs** (`model.operator`): a record serves a session only for an organization its use names or its pool reaches; without a `use` a person's record serves nobody else and an organization's that organization, and an empty use serves nobody.
  A use that names the person who owns the record serves every session of that person as well, in whatever organization and nobody else's (`operator.own`, ADR-1882 as amended on 2026-12-28): the row of `subscriptions.shared` must name the person, and without a stated `use` a record never serves so.
  The relay of a central executor checks the same (`relay.resolver`).
  A runner that does this announces `subscriptions.own`, and only then the hub lists and orders such a record there.
  A login that creates an organization's Claude record seals the use that names the organization, because a runner from before 2026-12-27 refuses one without a use (`credentials.subscriptions.new_fields`).
  A runner that does this for ChatGPT records announces `model.program_personal`, and only then the hub lists such releases to it (`kind` of `subscriptions.shared`).
  Towards a hub with `subscriptions.api >= 9` (for a person's records `>= 11`) the device lists the owner's records on its change notice.
  The elected device renews each further one with `PUT /v1/device/subscriptions/{id}`, its pending renewal in `runner.program_renewal`, one row per record.
  It reports per record ID what each needs (`quota.need` with `unavailable`, no quota reading; §10.6a).
  The hub keeps one change notice for all of them, which the list and the read of the primary record both clear.
  So the device reads the list first and the primary record only once the list was read; a list that failed, or a hub whose level the device does not know yet, leaves the notice to the next reconcile (`program_records.reread`).
  The list clears the notice before the listed records and the primary one are read.
  So when one of these reads finds the hub unreachable, `5xx` or `429`, the device remembers the owner in memory (`cache.unread`) and the next reconcile reads its records again, for both programs.
  A change can still be missed: another read of the primary record cleared the notice first, or the runner restarted before it repeated a failed read.
  So every device that holds the organization's key and does not renew its records reads the list every 900 s as well, and at once after a start (task `quota`, `quota.program_renewal`); the elected device reads both for the renewal.
  That regular read asks for the primary record only when the list names another ID or version of it than the device caches, or when only one of the two has it.
  A pending renewal of a deleted record, a further one or a primary one of an organization or a person, goes as a Claude one does (§10.6, `quota/renewal.py`): only when the owner's list does not name the record.
  A hub below `subscriptions.api` 9 has no such list, so towards it the pending renewal of a primary record stays, logged with the reason.
  While its feature `multi_agent` is off the hub answers that list empty, so an empty one ends a pending renewal or purges a cached record only when `GET /v1/device/state`, read after it, announces `subscriptions.api >= 9`; otherwise it counts as no list.
  The hub orders a further record only to a device that announced `model.program_records`, which this runner does.

### 10.3 Session environment (allow-list; nothing inherited)

`ANTHROPIC_BASE_URL=http://127.0.0.1:7700/model`, `ANTHROPIC_AUTH_TOKEN=<session token>`, `ANTHROPIC_API_KEY=`
(empty), `CLAUDE_CODE_MAX_RETRIES=3`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`,
`CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK=1` (a request the provider's safety classifiers flag ends with the refusal
instead of moving the session to another model, ADR-791), `CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK=1` (a model the
gateway or the provider refuses ends the request instead of Claude Code stepping down to an older model),
`CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1` (no model request for a terminal title, which nothing of the platform reads),
`DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1`, `DISABLE_AUTOUPDATER=1`.
The guest fixes no model ID.
For `subscription` and `api_key`: `ANTHROPIC_DEFAULT_OPUS_MODEL` and `ANTHROPIC_DEFAULT_SONNET_MODEL` = the hub's
`decisions.default_models` `{opus, sonnet}` (the catalog's `first_program_defaults`, today `claude-opus-5-6` and
`claude-sonnet-5-5`; decisions/CLI-355.md decision 9, owner decision of 2026-12-23), for every session of Claude Code:
a session started without `--model` stays unbound and Claude Code chooses between these two as before; a model passed
by ID is not touched by them.
The runner passes them unchanged (`agent_runner.sessions.start.model_body`) to a guest with the change
`CLI-355-default-models`; without the hub's values it refuses the start (`agent_start_failed`, details
`decision_missing default_models.opus`, or `decisions` without any decisions), never with a model of its own, and it
requires them first, so also on a VM of an older golden; with them, a guest of an older golden gets none
(`default_models_unsupported`).
The guest takes both or none on these accesses and sets nothing when none came.
On these accesses the runner also applies the hub's `decisions.model_guest_changes` `{model_id: change}` (the catalog's
`requires_guest_change`; the two 5.6 models need `CLI-355-default-models`; decisions/CLI-355.md decision 9, amendment of
2026-12-23) to the VM it starts or resumes on (`agent_runner.sessions.start.known_model`, by every start, start set up
again and resume): a model whose change the VM's golden does not hold is never passed by ID - a required model or a
binding fails the start (`agent_start_failed`, details `model_guest_change`; a start set up again on another VM ends the
session with it as well, never as `capacity_exhausted`), and a role or executor model is such a binding, because the hub
binds the session with its first order that names an access (`model.access_order`); only a model that arrives as an
unbound preference (`model_required` false) is left out and the session starts without `--model`
(`model_guest_unsupported`), a guard that a hub of this change does not reach -, and the default variables go only to a
guest that holds the change of both default models.
Without the field it refuses such a start (`decision_missing model_guest_changes`).
Both failures are decided at the step `model`, before the request reaches the guest, so neither counts against a
checkpoint the session restored (`agent_runner.sessions.failure.model_step`); the hub's next attempt after such a
failed start (`agent_hub.sessions.recovery`, `agent_hub.scheduler.health.avoided`) goes to another device while one is
eligible and restores the conversation.
For `platform`: `ANTHROPIC_MODEL`,
`ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL`,
`CLAUDE_CODE_SUBAGENT_MODEL` all = chosen model; `CLAUDE_CODE_MAX_CONTEXT_TOKENS` = catalog window when < 1 000 000;
`CLAUDE_CODE_MAX_OUTPUT_TOKENS` from the catalog when the model's max output < 32 000.

### 10.4 Usage, cost, context

Per request (journal `usage` → outbox `usage` delta): tokens from the stream; cost: OpenRouter `usage.cost`
(`cost_basis:provider`); API key: catalog list price × tokens (`list_price`); subscription: list price as
equivalent (`subscription_equivalent`).
This holds alike for Claude Code and Codex; a model the catalog names no price for costs 0.
A model with `long_context_price` is priced by it as a whole for each request whose input (`input + cache_read + cache_write`) is above its `above_input_tokens`.
Claude Code's own cost fields are never used (Spike C).
Context:
`input + cache_read + cache_write` of the latest request ÷ catalog `context_window`.
The deltas of a session are merged over 10 s into one outbox `usage` item (`runner.usage_pending`, written in the
journal page's transaction; the daemon task `usage_merge` writes due items every second and at once when the
session has ended; counters added, the other fields the newest – the hub's totals are unchanged; ADR-086 §3,
`model/merge.py`).
Only deltas with the same session, `model`, `access_origin` and UTC day of `at` merge (the hub
bills an item under its model and origin and prices and books it at its `at`, 12-billing.md §§2-4; a delta without
`at` has no day and merges): a delta with another model, origin or day writes the pending item first and starts a new
one.
The merged item's `at` is the time of its newest request that has a valid time (at most 10 s after its first,
never on another UTC day).
The runner does not know the price list versions (`billing.active` only), so a price list
whose `valid_from` falls inside a merge window prices at most 10 s of requests before it with the newer list.
The
platform budget counts the pending cost (§10.2), every pending item besides the bounded stored ones.

### 10.5 Model catalog (`model-catalog.json`, schema `contracts/model-catalog.json`)

`{"version":1,"access":{"platform":{"default":"deepseek/deepseek-v4.1-flash-1017","allowed":[…],"providers_allowed":[…]},"api_key":{"default":null,"allowed":[…]},"subscription":{"default":null,"allowed":[…]}},"models":{"<id>":{"context_window":…,"max_output":…,"price_per_mtok":{"input","output","cache_read","cache_write"}}}}`.
A model entry may also carry `long_context_price` (`above_input_tokens` and the four prices, §10.4).
The platform list names the models of DFX access: the default, `deepseek/deepseek-v4.1-flash-1214` and `deepseek/deepseek-v4-pro` (`decisions/CTR-02.md` decision 31b).
A session runs the one its task names; its context window and output limit come from the entry, and no limit is set in the program's environment at or above 1 000 000 and 32 000 tokens (`agent_runner.model.selection.platform_env`).
An entry under `models` opens no access: Codex's models are listed there with their prices only, and no access allows them (`decisions/CTR-02.md` decision 31a).

### 10.6 Quotas

- Subscription: for each owner the hub names in `device/state.quota_poll_owners` (the election is authoritative;
  the owner's sessions may run on another device), poll `ANTHROPIC_USAGE_URL` every 900 s (`Authorization: Bearer`, `anthropic-beta:
  oauth-2025-04-20`, 8 s timeout, no redirects; 429 → wait `max(retry-after, 300 s)`); parse with
  `agent_cli.usage.windows_snapshot`; outbox `quota`.
  That a changed quota reaches the user by the timer of this poll is a defect against [E-105](../KONZEPT.md#e-105): that the provider sends no event is not shown here, and no decision of the owner under point 7 is recorded here; the same holds for the other quota and spend polls of §10.6.
  Only one device polls per owner: among the online devices that can open the credential the one with the newest
  runner, among equals the one with the smallest ID (ADR-1027 §2).
  Since ADR-538 step P2 only the central executors that take the measurement are candidates, by the smallest ID, for
  every owner one of them is eligible for (§10.6b).
  A record not cached on that device is fetched
  from the hub after the desired state and the logs were refreshed (the owner may be ahead of the device's log copy;
  at most once per 900 s; `404` or a failed fetch skips the owner until then).
  For setup tokens the usage endpoint refuses access (`403 permission_error`: a setup token has only `user:inference`, KOR-71).
  Every `401`/`403` is reported with one outbox `quota {owner_id,unavailable:true,fetched_at}`: the hub drops the owner's windows (KOR-05) and the UI shows "not available".
  A refusal holds no reading back: the record is read again after 900 s like every other, for both programs, so a passing refusal ends with the next reading (amendment of 2026-12-27; before, one refusal stopped the readings of that record version for 24 h).
  The M0 LIVE check (`07-testing.md`) verifies the gateway path with the read-only current access token.
- Further subscriptions (KOR-69, ADR-090 §4; `quota/further.py`): towards a hub whose state carries
  `subscriptions.api`, the polling device lists the owner's `claude_subscription` records (`GET
  /v1/device/subscriptions`, at most every 900 s) and polls every non-primary one that holds a token with the rules
  above (900 s, also after `401`/`403`; `429`; a record whose version changed since its last
  measurement - a new login, a renewal, a re-seal - is measured at the next tick, §10.6a, but never before the wait
  after a `429` ended); items `quota {owner_id, subscription_id, windows | unavailable, fetched_at}` without
  `limited` (these subscriptions serve no session of the owner).
  A record under an older `CK` epoch than the newest
  one the device holds is first re-sealed under it (`PUT /v1/device/subscriptions/{id}` without a request), so a
  rotation by a client that does not know further subscriptions leaves none unreadable.
  A record without a token (not logged in) is skipped.
- Renewal of further subscriptions (KOR-71, ADR-092 §2; `quota/renewal.py`): the same polling device renews a full
  login (`kind: "oauth_login"` with `token` and `refresh_token`) `1800 s` before its `expires_at` and at once after a
  `401` of the usage endpoint (then it measures again at the next tick instead of reporting "not readable"): `POST
  CLAUDE_TOKEN_URL` (JSON `{grant_type: "refresh_token", refresh_token, client_id: CLAUDE_OAUTH_CLIENT_ID, scope}`,
  30 s, no redirects).
  The answer is sealed as the next record version and stored in `runner.subscription_renewal`
  (with the sealed record it replaces) before anything else happens - the key is read before the request (`cache.sealer`), since the row is the only copy of the new login -
  and **before** it is written with `PUT /v1/device/subscriptions/{id}` without a
  request; the row is written again on every tick (the token endpoint is not asked again for the record meanwhile)
  until the hub confirmed it, the record is gone (after `403` or `404` the owner's list does not name it;
  the hub answers a write with `403` and a read by ID with `404` also to a device that lost the owner's key, so without a list the row stays) or a newer login replaced it (after a `version_conflict` the
  current record decides: still the replaced refresh token, or the mark `relogin` that directly replaced the renewed version → merged into it; else dropped, `renewal.follows`).
  The row is dropped as well when the provider kept the refresh token and the record was renewed again since: it holds the row's refresh token, an access token that is not the replaced one, and a later `expires_at` (`renewal.outdated`, both programs).
  An equal, missing or unreadable expiry proves nothing, so the row is then written.
  An answer that names more than 32 scopes, the limit of the contract and of the login, gives no scopes: the record keeps its own, and the new tokens are stored all the same.
  A refused login uses up one refresh token at most: once the renewed login is refused as well, no further `401` renews it until the usage endpoint took its token again or 24 h passed (`renewal.REFUSED_AGAIN_S`; §10.6a), and a `403` never renews.
  Meanwhile the record is read every 900 s and reported with its need; a renewal for a `401` that failed for a passing reason is tried with the next refused reading.
  Right before the request the device claims the renewal at the hub (`quota/claims.py`, `POST /v1/device/renewal-claims`, 03-api.md §6.1), for the version it opened; the OpenAI renewer does the same, for primary and further records alike.
  It asks the provider only within 60 s of a granted claim; without one it reports nothing of the login and tries again after 60 s (log `runner.renewal renewal_not_claimed`).
  A request that ended without a new login, or was not made, gives the claim back by the `claim_id` the hub granted it with (`claims.give_back`; a failure of that only logs `claim_not_returned`); a renewal that is stored and waits for its write keeps it.
  The write of a renewal the provider gave says `renewed: true` (`cache.send_expecting`), so the hub ends the older claims of other devices; the mark of a refused one does not say it, and a hub from before the word is asked once more without it.
  Towards a hub without `subscriptions.renewal_claims` it reads its device state anew instead and renews only while that answer names it for the owner; when that answer announces the claims, it claims.
  `invalid_grant` → the next version without `token` and `refresh_token`, with `relogin: "renewal_refused"` (only
  while the same record still holds the refused refresh token); any other failure → again after 60 s. Rows of owners the
  device no longer measures are still written (the hub accepts the device that wrote the stored version) - unless
  the hub says the measurement runs centrally: then a runner device hands each row to the central executor instead
  of writing it (§10.6b).
  Setup-token
  records are never renewed.
  A person's own Claude login (the primary record) that holds a refresh token is renewed by the same steps, towards a hub with `subscriptions.primary_renewal`: written with `PUT /v1/device/credentials/{owner}/claude_subscription` and `renewal: true`, its row in `runner.credential_renewal` (`quota/subscription.py`).
  The device the hub names renews it, as every other login of either program: only central executors once one is eligible for the owner, an ordinary runner until then (ADR-1882 as amended on 2026-12-28).
  A stored renewal is also written after the hub named another device for the owner, as a ChatGPT one; the provider is not asked again for it.
  Towards an older hub it is not renewed.
  When its owner chooses its use while a renewal waits or is under way, the record is no primary one any more: the row moves to the table of the records by ID and is written there, for both programs, only over the login it was made of (`quota.renewal`, step 8).
  When another record took its place while a renewal waits, also one with a lower version, the row goes only once the owner's list no longer names the old record; the new one is then cached, measured and renewed.
  The marks of the owner's list decide which record is the primary one, for both programs alike: a marked record takes the place of the cached one also while that is still listed, as a further one, and whether or not a renewal of it waits.
  Without a waiting renewal the new record takes the old one's place as soon as the device reads it, after a change notice, for a renewal or with the next list of its owner, on every device and for every kind of login, also a setup token or one the provider refused to renew (`credentials/subscriptions.py`).
  Where the device holds a primary record twice, under its owner and by its ID, the list of its owner brings both copies to the login the hub holds, whichever was behind and also at the same version (`_outdated`, `_later`).
  Neither request nor answer is logged.
  The provider revokes the former access token with
  the exchange (HOT-26, ADR-092 §5): right after the row is stored and before the write, the new token becomes the
  pool's entry `sub-<id>` (identity of the coming version) and the sessions of this device bound to it are provisioned
  at once (`model.gateways.hand_over`; a failure only logs `runner.renewal hand_over_failed`).
- The ChatGPT subscription login (`openai_subscription`, owner decision of 2026-12-14; `quota/program_quota.py`): the owner's polling device - the one that polls the Claude subscriptions - reads the quota of the owner's logins, after their renewal in the same tick, only towards a hub with `subscriptions.api >= 8`;
  every record of the owner is measured alike and by its ID (amendment of 2026-12-27 of ADR-1882); towards a hub with `subscriptions.api` 8 or 9, which takes no record ID with `family`, only the record of `/v1/device/credentials` is read, as before;
  an organization that holds the record (ADR-1882 as amended on 2026-12-21) is such an owner, measured by the device the hub elects for it (ADR-1892 section 6 as amended, [KONZEPT E-95](../KONZEPT.md#e-95)).
  A device that is no central executor reads it only towards a hub that says `subscriptions.family_elected` (`program_quota.here`): an older hub refuses the reading from any device but a central executor, so towards it such a device opens no login for it, fetches no record for it and never asks the endpoint.
  The hub elects the newest runner of the owner's online devices, so it comes before a runner that reads the Claude subscriptions alone (ADR-1027 §2).
  It reads `GET config.PROGRAM_USAGE_URL` (`https://chatgpt.com/backend-api/wham/usage`, fixed in the code), the request the pinned program reads its windows with (tag `rust-v0.166.0`, `codex-rs/backend-client/src/client/rate_limit_resets.rs` lines 69-80 and 124-129).
  It sends the header set of that client (`client.rs` lines 257 and 294-313): its `User-Agent` for the pinned version `config.PROGRAM_VERSION` (`program_quota.user_agent`), `Authorization: Bearer <access token>` and `ChatGPT-Account-Id: <account>`, and no `Accept` of its own.
  The system part of that `User-Agent` is the host's as the client's `os_info` names it (`program_quota.os_part`): on Linux the distribution by `ID` and `VERSION_ID` of `/etc/os-release` (`Ubuntu 24.4.0`, `Debian 12.0.0`), `Linux Unknown` for another distribution or without the file (the fallback of `os_info` 3.14.0, the version the client pins), on macOS `Mac OS <version>`.
  The windows come from `rate_limit.primary_window` and `.secondary_window`, named by their length (5 hours `five_hour`, a week `seven_day`, `parsers.program_windows`);
  the rules of the schedule are those of the Claude subscriptions, per record (900 s, also after a refusal of the login, `429`, a version not read yet at once, its first reading tried again after 30, 60, 120 and 240 s when it failed for a passing reason).
  A refusal is a `401` or a `403` whose body is the endpoint's JSON error; a `403` with any other body (a challenge page of an edge in front of the endpoint) is a failed read, read again as any failed read and never reported `unavailable`.
  The items are `quota {owner_id, family: "openai", subscription_id, windows | unavailable, fetched_at, account_ref?}` without `limited` and `need` (without `subscription_id` towards a hub below `subscriptions.api` 10; what the login needs is an item of its own, §10.6a);
  `account_ref` names the account of the read login towards a hub with `subscriptions.api >= 11`, from the login's own account ID and address and without a request (`quota.program_account`);
  the hub keeps them with the record and decides from them under the record's own access keys (03-api.md §6.1); while its feature `multi_agent` is off it drops them like an item it ignores.
  After a `401` the login is renewed once before the refusal counts (§10.6a).
  After a `429` of a session on such a subscription, a person's own or an organization's, its record is read at once (`quota/after_limit.py`, `key_of`).
- A record of either program the elected device cannot open is tried again with its rounds (`quota/unopened.py`).
  A record it refuses while it fetches it (an author it does not know, a signature that does not verify) is never cached; it is fetched again every 900 s, and each refused fetch counts as a failure to open it, also while a former login is cached (`credentials/cache.py`, `refused`), whatever the versions of the two.
  When it still does not open 300 s after its first failure, the device reports it once per hour towards a hub with `subscriptions.renewal_claims`: `quota {owner_id, subscription_id, unopened: <version>, fetched_at}`, no reading.
  The hub then elects a candidate that opens it (03-api.md §6.1, ADR-1027); the failures are forgotten when the record opens, has a new version or was stored again, which the signature tells.
  The signature of a refused record is not proven; it is only compared, so it says whether two answers of the hub are the same record.
  While the hub's last answer for a record stands refused, the login cached under its ID neither ends those failures by opening nor counts its own.
  A refused answer stands until the record is fetched again, under its owner or by its ID, or until the owner's list no longer names it as one that is read by its ID (`credentials/subscriptions.py`, `_drop_refused`).
  The order in which the fetches began decides, not the order in which they ended: a refusal of an earlier fetch says nothing after a later one found another login (`credentials/cache.py`, `answered`).
  A refused fetch counts, and is reported, with the time it began (`fetched_at`), so the hub never holds it against a login stored after it.
  Right before the report is stored the device checks that the refusal still stands, and for a login that did not open that it is still the cached one; else nothing is sent.
  The cause `failure: "unopened"` (`quota/outcome.py`, below) is sent beside it at the first failure: it names no version and moves no duty.
  The hub refuses a reading of either program from a device it did not elect with `403 forbidden` and keeps nothing of it; a report with `unopened` it takes from every eligible device, so all failures of a round count although the first one moves the duty (03-api.md §6.1).
- A stop of the daemon cancels no renewal under way, of either agent program, for as long as its supervisor waits (7 s from the signal, §1.1): the request to the provider and the storing of its answer go on (`renewal.to_end`), and no request begins while the daemon stops (`claims.allowed`).
  This holds for every round: the regular one, the one after a `429` and the one after a login.
  The last two run in tasks of their own, which the supervisor does not know: the task `quota` ends them and waits for them before it ends itself (`after_limit.end`).
  After these 7 s the request is cancelled, and an answer that comes later is lost.
- A login is measured at once (`quota/after_login.py`; amendment of 2026-12-27 of ADR-1882): when the owner's records were read again on the hub's change notice, and when this device stored a login itself, one round of the task `quota` runs without waiting for the next tick, for both programs.
  Until that round ends the pollers of both programs pass over every login they have read already, and no renewal begins that is only due (`quota/ahead.py`), so a new login waits for the one read or renewal under way; the regular round after it makes up for the rest.
  After two rounds in a row that passed something over, counted from the last one that also made something, the next one first makes one read or renewal that is due, so notices without a pause keep no login from being read or renewed; a login noticed during that read is the next to be read, and one whose own round it is waits for that one read as well.
  What is due stands in a queue, and the one that waits longest goes first, so neither a renewal that keeps failing nor logins that become due anew hold another one up.
  When that one is no longer due, the round makes none and the next one goes on, also when rounds fail.
  The read after a renewal of this device counts as due, not as a new login, also when the answer to its write was lost; a login stored under the same ID after the record was removed is a new one.
  A central executor whose last desired state does not name it for the owner yet - the first subscription of an owner - fetches the state first; a device the hub does not name reads nothing.
- A measurement without a reading says why (`quota/outcome.py`, ADR-1892 §6d): towards a hub whose state carries `subscriptions.outcomes` true each poller sends `quota {owner_id, [subscription_id, family], failure, fetched_at}` with the cause;
  a refused login keeps `unavailable`, and a record without a token is reported as `no_login`.
- `fetched_at` is the time the read of that record began, not the start of the round, which reads many records one after the other (`quota/reading.py`, ADR-1892 §6d); the schedules count from the round.
  Towards a hub whose state carries `subscriptions.read_copies` every item but one with `unopened` names the record that was read: `read_copy {id, sig}`, for both programs, a person's record and an organization's.
  So do the readings the model relay takes from the headers of an answer (`relay/loop.py`, `quota_body`): they name the record whose token was sent, and the readings of another login that took its place are counted on their own.
- A record removed and stored again has the same ID and begins at version 1 again (`quota/replaced.py`): the signature tells the two logins apart, for every poller of both programs.
  Nothing kept of the former login holds for the next one - its refusals (`runner.login_refusal`), its need, the wait after its failed renewal, its account, its unknown address, its failures to open -, and it is read at once or once the wait a `429` demanded is over.
  No item judged of the former login is sent once the next one is cached, also in only one of the two places a primary record is kept in (`credentials/subscriptions.py`, `stands`).
  This holds as well once the next one has left that place again (`cache.superseded`).
  One rule tells the newer of two logins of a record in every place (`cache.later`): the higher version, unless the lower one was signed later; at the same version the one signed later.
  A login is no longer the present one (`cache.superseded`) when a generation began after it was signed, when one of the two places holds a higher version of the present generation, whatever clock signed it, or when a login of its version or a higher one, in either place or gone from one, is the later one.
  Such a login serves nobody, neither its owner nor through a release: the record is read anew, and it is unreadable while the hub still answers a former login (`cache.opened_copy`, `subscriptions.present`).
  An opened login is judged once more before it is given to a session or a release, because another read may bring a withdrawal while it is opened (`subscriptions.opened` with `serving`).
  An answer of the hub counts as overtaken when this device cached another login of the record, at that version or above, after the read began (`cache.learnt`): it takes the place of none and begins no generation, also when a cache still holds the login it brings, and the record is read again.
  A lower version alone does not say so, because the clocks of two authors may differ.
  The comparison and the item are one transaction under the lock of the record that every change of the two places takes first (`cache.lock_record`), so no login enters an empty place in between.
  A device that missed the removal holds the former login at a higher version.
  It takes the next one in its place, for both programs and for primary and further records, only when the signed header names a later time (`ts`) than the cached one (`credentials/cache.py`, `stored_again`); any other lower version stays refused as a rollback.
  The time that login was signed is the start of the record's present generation (`cache.former`, `runner.subscription_generation`): any version signed before it is refused as a rollback, also a higher one, for example version 4 of the former login after a reset from version 5 to 1.
  A login signed later at the very version the device holds, or held last, begins a generation as well: every write signs a higher version, so it was stored again, for example from version 1 to 1.
  When the device saw the later one of two logins of the same version first, the earlier one is refused as a rollback in both places, although no start is known (`cache.former`).
  That refusal begins no generation, so the next write of the record has a higher version and passes: a valid login whose author's clock is behind is never refused for good.
  A generation that began holds without a copy too: while both places are empty, a login signed before its start is refused.
  A login the hub serves once the device held none of the record any more is the present one, also when its author's clock is behind the one that signed the login before it, or names the same millisecond: its readings, failures and needs are sent.
  It begins a generation only when it was signed after the login that left and has the same version or a lower one (`Known.left`).
  Limit: else it begins none, so the device takes a former version with a higher number when the hub serves that one again.
  While one of the two places still holds the former login, the device cannot tell such a login from a rollback, and it counts only from its next version on.
  A refusal and the time it was served are stored in one transaction under the record's lock, before the refusal is raised, so the retention never ends the start in between (`cache.note_served`).
  A refused login moves no start: what was written while it was judged is undone in that transaction (`cache.taken`).
  The start is kept by the record ID for both caches, through a restart, a purge and this device's own writes, and only the next reset moves it on.
  It ends when the record is really gone: neither cache has held it, and the hub has served no former version of it, for 90 days (`cache.prune_generations`, task `retention`).
  A record that was never stored again has none, so different clocks refuse nothing there.
  This device signs no version of a record earlier than a login of it that it knows or the start of its generation (`cache.sealer`, `Known.signed_at`), so none it replaced looks like one stored again.
  Version 1 of a record whose login it knows stores a deleted record again: it signs at least one millisecond after the latest login it knows, because an equal time begins no generation at any reader.
  A version it writes over a former one the hub serves takes the place of a login with the same or a higher number, so it is signed at least one millisecond after that one as well (`Known.binding`).
  Every version between the two that the hub serves again is then told as a former one, for example one from before a release was withdrawn.
  Once the very login written over, told by its signature, was itself signed after a login that left both places, that one binds no later write (`Known.replaced`).
  Another login of the same version proves nothing: a renewal that still waits may have been made of one from before the withdrawal.
  No version this device signs releases more than any login it holds at that version or above, in either place, or than the one signed last when that one is gone (`cache.narrowed`), whoever writes: a login, a renewal, a mark or a new seal.
  Without a copy of that login only the permission for the owner's own sessions stays.
  The same is asked again right before every request of a write, a repeated one as well (`cache.checked`): when a withdrawal or a reset was read since the write was sealed, it is not sent, and the writer reads the record again and seals anew, as after a `version_conflict`.
  A primary record of the second program that is read by its ID is cached under its owner, except where this device learnt of the owner's record or its deletion after that read began (`subscriptions._as_primary`, `cache.settled`).
  A `404` for a record by its ID also ends the copy under its owner: the owner is read again, and without an answer the copy goes all the same (`subscriptions._gone_at_owner`).
  An answer that does not verify counts as none, whatever ID it names, and only the copy of that record goes, never one that replaced it meanwhile.
  No read of the record that began before the device learnt of the deletion, by its ID or by its owner, enters a cache any more (`cache.dropped`).
  A list of the owner's records that no longer names a record says the same as a `404`: its copy by the ID goes, the copy under the owner goes as above, and an answer to a read that began before the list is refused, also of a record this device did not hold yet (`cache.unlisted`).
  What each list left out counts for every read that began before it came, also when an older list that still names the record arrives later (`cache.Lists`).
  When the list comes while such an answer is being stored, the login leaves right after, and the sessions that hold it lose it (`cache.left_out`).
  So does a login whose deletion the device learns while its own write of it is under way, and any such login when the read or the write is cancelled at whatever place (`cache.storing`).
  Exactly that login leaves both places, told by its signature, never one that was stored meanwhile (`cache.recall`).
  It leaves each place on its own, so a failure at one never keeps it in the other.
  The first version of an own write leaves too and is read again at once, because the deletion may be the one of the record before it, stored again under its ID, and only the hub can tell.
  An empty list of the second program counts only once the hub says that it serves that kind: until then it refuses such an answer and purges nothing.
  Only a read that is cut short before it has that proof takes the login it just stored back, because nobody else would ask for it; one that is still there comes back with the next reconcile, or, while the hub does not serve that kind, with the next read by its ID.
  A login that leaves this way takes the copy of the record it superseded with it: a withdrawal signed by a clock that is behind counts only while it is held, so the release it withdrew would serve again.
  An answer that comes while an empty list still waits for its proof makes no copy newer than that list; the owner is read again.
  A copy this device wrote after it asked for the list, by the ID or under the owner, is maybe newer than the list: it is read again once every copy the list proves gone has left and the other records of the list are up to date, and only an answer to that read removes it.
  Each of the two copies has its own time of writing (`cache.wrote`): a later login under the owner keeps no old copy by the ID, and the other way round.
  While that read brings no answer the copy stays, and the owner is read with the next reconcile.
  A copy under the owner whose record the hub still answers there, also in a former version, counts as newer than the list from the beginning of that read on, unless this device learnt of a deletion since (`subscriptions._gone_at_owner`).
  When any of these reads is cancelled after the deletion is proven, the copies leave and the sessions hear of it before the cancellation goes on (`cache.finished`), and the owner is read with the next reconcile.
  An entry of the pool whose login is no longer the present one leaves the pool before the record is read again, and one whose newer login is held here already gives way once that one is opened, or leaves when the opening fails or is cancelled (`model.operator._shared_entry`).
  Before an opened login serves, and before an entry of the pool is kept on, the device asks once more whether a cache still holds this very login and none newer is known (`cache.serves`).
  The locks of the reads by an ID are never those of an owner (`cache._record_lock`), so no record holds a read up by an ID it was given.
  Where only one of the two names no use, a primary record that serves its owner without one (`model.operator.serves_owner`) allows the own sessions and nothing else, and any other record allows nothing.
  Such a write begins no generation on this device (`cache._stands_in`): it takes the place of the newer logins in both caches, so it serves and is measured at once, and the newer login is taken again when the hub returns to it at a version above the write.
  Only logins the device knew right before the write give way (`cache.before_write`): one that arrived while the write ran may be another device's later one and stays, whatever its clock says; the owner is read again, and until then the written lower version serves nobody.
  The last login that gave way stays in mind (`cache.note_gone`).
  Where the hub was back by exactly one version, the newer login has the version of the write and was signed before it, so it stays refused until its next version.
  Other devices that hold the newer login take the write when it was signed later than that one, else once its version is higher.
  A login a person asks for over a former version of a primary record keeps the words of the login the device holds, and none without one; of the use it keeps only what both name, so it signs no withdrawn release anew (`credentials/program_records.py`, `_previous`).
  A version is a former one when this device refused it as a rollback, or took it although the other place or a login gone from one knows a newer login (`cache.replaceable`, `cache.superseded`).
  Below the version of the login the device holds it keeps no release at all, only the permission for the owner's own sessions that both name (`cache.own_use`).
  The login it holds is the newer one of the copy under the owner and the copy by the ID, never one this device knows a newer login of, also when that one has left its cache (`_present`).
  A use that is null or out of form on either side allows nothing, and one that is missing on one side allows what the rule above says (`cache.allowed`): the own sessions of a primary record that serves its owner without one, else nothing.
  The write names the signature of the refused version, so the hub refuses it when another login was stored since, and the next attempt reads that login and keeps its words.
  That holds also when the request names the ID of the primary record (`credentials/subscriptions.py`, `store_login`).
  A login over a refused version of a further record fails instead, and so does every login no person asked for.
  Over a former version of a further record that was not refused, because only the owner's copy knows the newer login, a login a person asks for keeps words by the same rule (`credentials/subscriptions.py`, `_kept`).
  Whether a record serves anybody but its owner is judged on no login this device knows a newer one of (`subscriptions.present`, `model.operator._shared_entry`): the copy is read anew, and a former one releases nothing.
  No session of an organization opens such a login either (`credentials/program_records.py`, `_open`).
  The owner's own sessions run on the copy under the owner by the same rule (`cache.opened_copy`), also when it is read for the first time: a lower version than the one held by its ID gives them no login until the hub answers the newer one.
  When the clock of the author that signed the reset was ahead, a next version from an author with a right clock is refused as long as it names a time before the start; the device uses the login it holds until a later write.
  A reset of which the device reads only a version higher than the one it held looks like an ordinary write: it begins no generation, and the device knows of no reset then.
  The list of an owner names the version and the signature of each record, so after a change notice of the hub the device reads only the listed records it does not hold as exactly that login (`subscriptions._current`).
  An older hub's list names no signature; there the device reads every listed record of that owner once after a notice, also at the version it holds (`subscriptions.noticed`, `cache.owed`).
  Only a read that may succeed later is repeated, with the next reconcile.
  A list without a notice reads changed versions, and at the same version only a record whose last answer was refused or whose copy under the owner has another signature than the one by ID (`subscriptions._outdated`).
  The address round and the pollers take the same one of two copies of a record (`subscriptions.one_copy_each`).
  Because the time is compared and the reads of one record run one after the other, an earlier answer of the hub never replaces a newer login; a renewal of the former login that still waits for its write ends as after any newer login (§10.6a).
  The mark `relogin` at the next version proves nothing for such a renewal once the device knows of the reset; the same refresh token still does, since the waiting row is the only copy of the token that replaced it (`quota/renewal.py`, `follows`).
  A waiting renewal is never written over a login from before the reset that the hub serves once more (`renewal.ended`): it waits until the hub serves the present one.
  When the author's clock was behind the one that signed the former login, the record stays refused until a later write of it.
  When an author's clock was ahead as it signed a former version, a hub that serves this version, set back or on purpose, can put it in the place of a newer login of the record; nothing else on the device tells the two apart.
  A hub can also show a device that holds nothing of the record a former version first, hide a reset from it, or answer `404` and then a former version of a record this device never saw reset.
  Once 90 days have passed without the record and without a former version of it, the device knows of no reset any more and holds nothing: a hub can show it a former version then, too.
  Before, it never makes a device take a version signed before a reset the device knows, and it never makes it take a record no permitted author signed.
  The copy by ID of a primary record gives way to the owner's copy at a lower version by the same comparison only.
- Addresses (`quota/addresses.py`, ADR-1892 §6d and §6e): a login stores its address with the record (§11.8); at the start of a round, before the readings, the device writes what is still due.
  That is the address sealed for each organization the hub names due under the newest `OK` it holds, and for the record's owner (`owner_due`) under the `CK` epoch of the record.
  It asks the hub when it holds a new version of a record and every 900 s.
  The address is the one the record names, for ChatGPT the one of its access token first; where it names none, the owner's address the hub holds under an older epoch is opened with that epoch's `CK` and sealed again;
  a Claude record without either is asked for at the provider's profile endpoint, once per login: another one is asked about anew.
  An address the record names is stored whatever became of its login.
  When nothing names an address, nothing is written: the log names the record (`address_unknown id=…`), and a record the hub holds no address of is reported with the need `address_unknown` (§10.6a).
  The provider names no address only when it answers so: `401`/`403` (no right to the profile) or a profile without one; a transport error, `429`, `5xx` or a malformed document is no answer.
  A login of either program is measured only after the round that judged it, by its version and its signature, so a new login of a record nobody names sends no reading without its need (`need.waits`).
  That costs a new login no time: the round that runs at once after it (`quota/after_login.py`) judges it first and then measures it.
  Where the device holds a primary record twice, at whatever versions, the round judges the login the readings use.
  That is the copy by ID when it is newer and no longer marked as the primary one, because its owner chose its use meanwhile.
  One that is stored again under the same ID and version between that round and the readings waits for the next round, and nothing said of the login before it is reported of it.
  While the hub or the provider gives no answer about such a login it stays unread and is asked about with the next round; every other record is read.
  A write refused for one organization is repeated per organization, so it keeps the address from no other.
  An epoch the device does not hold is left for the next round; the address, the token and the keys are never logged.
- Platform key: `GET <openrouter>/api/v1/key` every 900 s → `spend_snapshot` → device metrics
  (`agent_runner_device_model_spend_*`), operators only.
- Tokens are never logged, never written to disk outside the encrypted credential record (and its sealed pending
  renewal); the only exception is the login's own plaintext store in `tmp/login-<id>` while a full login runs (§11.6),
  removed on every path and, after a crash, at the next start of the daemon.

### 10.6b The central executor (ADR-538 §1, §2 and §6, step P2)

A central executor is this program on the hub host, never on a runner device (D-538-2 as changed on 2026-12-16; `agent_runner.central`), while a valid central certificate
names it (`central.role.acting`: the certificate of the desired state verifies under the root key, and the verified
platform log certifies this device with its own keys at or before the certificate's `seq`); it is then no runner
device.
There is no setting of the role (ADR-820 §3: the root names the executor, the hub sends the certificate, the
device only checks it).
While it acts, by the desired state of the last reconcile (`central.role.current`): the
heartbeat's `capacity` is all zeros (`vm.heartbeat.NO_CAPACITY`) and the warm pool is empty (`VmEnv.pool_size` 0, its
pool VMs are deleted), so no session is placed on it; the work VMs of scope `login` stay (the login VMs of its own
logins, `LOGIN_SANDBOX=vm`); `doctor` `hardware_only` answers ok `central_executor` by the same check of the signed
device state and the stored platform log.
Every runner of this release announces the features `central.requests` and
`central.measurement`, and that it takes a handed-over renewal of a ChatGPT login too, `central.program_renewal` (`sync.ws.CENTRAL_FEATURES`), and an installation that can serve the relay (`RELAY_URL` and
`RELAY_LISTEN`, `relay.tasks.configured`) also `central.relay` and `central.secrets` (`sync.ws.RELAY_FEATURES`); the hub uses them only for a device a valid certificate names.
Since step P4 `sync.ws.CENTRAL_FEATURES` also holds `central.revocation`, under the same rule.
It also holds `central.renewal_freshness`: before a pending renewal of either kind is written into a record that changed meanwhile, the runner checks that the record holds no newer access token of the same refresh token (`quota.renewal.outdated`), and such a renewal ends as `superseded`.
The hub gives a renewal it opened again only to an executor that announced it.
Every request of the hub client names these two abilities in the header `Agent-Renewal-Features` (`sync.ws.RENEWAL_FEATURES`, `sync.runtime.build`): the hub lists such a renewal by the request, not by the last announcement, which after a rollback is that of the newer runner.
The device requests reach it as the hub's `preferred` device (03-api.md §4.16a), and it measures and renews the owners
`quota_poll_owners` names, with the code of §10.6.

**What the device reads of `central`** (`central.role`): `functions` - what runs centrally now -, and `certificates`,
which it checks itself (zero trust): a certificate names an executor only when its signature verifies under the
configured root key and the platform log this device verified certifies its device now, by a certification made at
or before the certificate's `seq` (04-crypto.md §4.15a).
The executor's keys come from that log.

**A runner device hands its pending renewals over** (`central.renewals.hand`): while `functions` names `measurement`
and no valid certificate names this installation, the `quota` task does not write the pending renewal of a further subscription itself, a row of
`runner.subscription_renewal` (Claude) or `runner.program_renewal` (ChatGPT).
Both kinds go the same way; a renewal of a primary record is not handed over.
On every tick (30 s) it seals each row for every central executor it confirmed
(by device ID; 04-crypto.md §4.15c), signs it and sends `POST /v1/device/renewal-handovers`, one request for every 8 executors.
The hub refuses a request without an executor that may take the renewal with `params_invalid`, and the next one is sent; an end or `handed: false` needs no further one, and `refused` counts only as the answer to the last.
The hub's
answer is carried out: `handed: false` - the device writes the row itself as before (§10.6); `handed: true` - the row
stays and is handed again with the next tick; `confirmed: true` - the row is deleted (`runner.renewal pending_dropped
… reason=handed_over_<outcome>`, for a ChatGPT login `program_pending_dropped`); the hub says so once an executor ended it (`written`, `gone`, `superseded`) or the
newest copy of every executor is `refused`; while one copy is refused and another - of another executor or of the same
executor's newer certification - is still open it is `confirmed: false` and the row stays.
No confirmed executor, a refusal or a transport error: the row stays, the log says
so (`runner.central handover_waiting`, `handover_failed`), and the next tick tries again.
The device never writes a
renewal the hub did not hand back to it.
To a hub whose `central.api` is 4 or more it names the generation of the row, the digest of the signature of the record the renewal replaces (04-crypto.md §4.15c).
An older hub cannot tell a login from the one stored before it under the same ID, so its `confirmed: true` deletes nothing: the row stays and the log says so once (`runner.central handover_unproven … reason=hub_api`).
A renewal of a ChatGPT login goes only to an executor that announced `central.program_renewal`: the hub stores no copy for an older one, which would keep the row as a Claude one, and answers `handed: false` while no other executor takes it.

**A central executor takes them** (`central.renewals.take`, only while a valid certificate names the installation):
for each entry of `central.renewals` it checks the sender's signature with the sender's key from its own verified
platform log, opens the seal with its device key and checks that the two records name the record, the owner, the
versions `base_version` and `base_version + 1` and one subscription kind this release knows; then the row is kept as its own pending renewal, in the table of that kind, and written by
§10.6 (which also settles a record that changed meanwhile).
When the row is gone it confirms with how it ended -
`written`, `gone`, `superseded` - (`POST /v1/device/renewal-handovers/confirm`).
An entry that does not open or names
other records is confirmed `refused`; one from a sender its platform log shows decertified or whose signature fails is
refused only once its verified copy reached the hub's head (`central.platform_head`) and waits before
(`reason=log_behind`: the sender may be certified again with new keys, ADR-471); a sender its platform log does not
know yet waits for the log (`reason=sender_unknown`); a record it is itself writing a renewal for, or of which it took
another entry not yet confirmed, is taken after that one ended.
A refusal closes only this executor's copy at the hub.
An entry with a generation is taken only when its second signature verifies and the opened base record yields that generation; one without comes from an older runner and is taken as before.
A kind that is no text of a known subscription kind is refused, and an entry that fails in any other way is logged by the name of its error, stays at the hub and never stops the entries after it (`take_failed`).
A hand-over it confirmed that a later state still lists is confirmed again with the same outcome and never taken again: the hub skips a confirmation that does not name the generation, as a hub release of before sends it to the store.
Log: `runner.central taken`, `confirmed`, `take_refused`, `take_waiting`, `take_failed`, `confirm_failed`.

**A runner device hands its minted GitHub tokens over** (step P4, `central.minted.hand_all`, reconcile step
`central_minted`, order 72): while `functions` names `revocation` and no valid certificate names this installation,
every row of `runner.github_minted` (the owner and the SHA-256 of a token this device minted, `github.revoke`, KOR-40)
is sealed for every central executor it confirmed (at most 8, by device ID; 04-crypto.md §4.15h), signed and sent with
`POST /v1/device/minted-handovers`.
The hub's answer is carried out: `handed: false` - the row stays and this device revokes the token itself on a disconnect, as before; `handed: true` - the row stays and is handed again with the next reconcile; `confirmed: true` with `outcome: kept` - one executor kept the hash and the row is deleted (`github.revoke.drop_digest`).
`outcome: refused` (the newest copy of every executor is refused) is never a confirmation: the row stays, the log says so once (`runner.central minted_refused`), the device keeps revoking the token itself, and `doctor` `hardware_only` keeps naming `store:github_minted`, so the strip waits for it.
No confirmed executor, a refusal or a transport error: the row stays, the log says so (`runner.central minted_waiting`, `minted_failed`), and the next reconcile tries again.
Until the row is deleted the device still revokes the token itself on a disconnect.

**A central executor keeps them** (`central.minted.take`, only while a valid certificate names the installation): for each entry of `central.minted` it checks the sender's signature with the sender's key from its own verified platform log, opens the seal with its device key and checks that the hash yields the entry's `ref`.
It then notes the hash in its own `runner.github_minted` (`github.revoke.keep_digest`), reads the owner's GitHub records into its credential cache (`credentials.identities.refresh`) and confirms its copy `kept` (`POST /v1/device/minted-handovers/confirm`).
It confirms only once a cached `github` record of the owner (the legacy kind or an identity record) opens to a token whose SHA-256 is the handed hash, or every record the hub names for the owner was read completely and none holds it.
Read completely means: the legacy kind of a user was read (a record that opens, or `404`), and every identity record of the owner's list is cached at its listed version and opens; then a reconnect replaced the token or the owner has none, and keeping its hash is harmless.
While a read failed or a listed record is missing, outdated or does not open, the copy stays open (`minted_take_waiting … reason=record_unread`) and is tried again with the next reconcile, so no copy stays open once the records are readable.
A disconnect of the owner then revokes the token there exactly as `github.revoke` does on the minting device.
An entry that does not open, names another hash or fields it cannot bind is confirmed `refused`; the platform log decides a wait (`sender_unknown`, `log_behind`) as for a renewal.
Log: `runner.central minted_taken`, `minted_confirmed`, `minted_take_refused`, `minted_take_waiting`, `minted_confirm_failed`.

**A central executor reports its archive channel** (step P4, ADR-538 §4b point 3, `central.channel.report`, reconcile step `central_channel`, order 73): with the setting `ARCHIVE_URL`, while a valid certificate names the installation and the hub's `central.api` is 3 or more, it writes the outbox item `central_channel {url, at}` once per URL and daemon start (03-api.md §6.1).
The hub names the address as routing metadata in the route of a pre-check and in `central.transfers`; the channel itself is a later step.
Log: `runner.central channel_reported`.

Not moved by step P2: the platform key's spend and the DFX key
issuer (§10.9) stay on the devices that hold those files until step P3; devices of an organization hand nothing over
and are candidates of the election only for an owner no central executor is eligible for (D-538-1, amended by
the owner's order of 2026-12-21, "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderes").

### 10.6a What a subscription needs (SUB-NEED, 2026-12-01: ""nicht lesbar" darf es nicht geben")

A subscription is never left "not readable".
The device that measures a record judges from the opened record and
from the usage endpoint's answer (`quota/need.py`):

- **cause** - why it is, or soon will be, not measurable: `token_expiring` (a token without refresh token - a
  `login_token` of the agent tool, a full login without one - ends within 6 h), `token_expired` (`expires_at` passed),
  `token_refused` (the endpoint answers `401` for a token that has not ended by its own time and that nothing renews),
  `renewal_failed` (the refresh token was refused - `relogin`, no token any more - or the renewed login still gets `401`).
  A `403` of the usage endpoint is no cause, for both programs: it refuses the reading and proves no dead login (a setup token, §10.6).
  The record is reported `unavailable` without a need for it and stays in service, and the hub names the refused reading as its own need `unreadable` (ADR-1892 §6f); a need its own time or an earlier `401` of the same version gives stays, and only the metric below names it (`token_refused`).
  A full login with a refresh
  token is renewed before its end (§10.6), a record logged out by its owner needs nothing.
  `address_unknown` (ADR-1892 §6e): the hub marks the record `owner_due`, and neither the record nor the provider names its account's address (§10.6); its owner logs it in once.
  Its blocker is `manual`; it yields to every cause of the token, and starts neither a login of the platform nor an alert.
  `login_incomplete` (ADR-1892 §6e, blocker `manual`, before every other cause): the record holds no login and nothing a login left.
  The device says only that, in the round it opened the record and then every 900 s (`quota/need.py` `REPEAT_S`); **the hub decides** when no login can fill it any more, and removes it.
  The hub needs a report more than 120 s later than the last write of the record, which the first one seldom is.
  Before every such report the device reads the record from the hub again (`reread`) and reports nothing when that one holds a login, has another version or is not read: a record deleted and stored again has the same ID and version, and the device's copy may be the one before.
  The report carries the time before that read.
  A login found that way is read like a new version, as soon as the address round has judged it (§10.6), and no `no_login` is reported for it.
  A read of the record that failed is tried again after 30, 60, 120 and 240 s, then every 900 s; the round of the owner's own record comes earlier for it.
  It names the `version` of the record the device opened, and no other cause does, and its item always names the `subscription_id`, also of a primary record: the hub removes nothing while another version is stored, and it reads the record's age from its own time, never from the device's.
  The version and the judged body are of one cached row, read once: a login stored before the report leaves the older number in it, so the report changes nothing.
  Without a known version there is no such report.
  - The opened record is still its first version, holds no login and nothing a login left (no `relogin`, `expires_at`, `scopes`, plan or account, and no kind of a pasted token).
    A record logged out by its owner keeps what its login left, so it is never one.
  - A login that completed and has ended since - its renewal refused, its token over - is never one, also when nobody names its address: the record keeps its name, use and history and waits for its owner's login.
- **blocker** - what stops the platform: none (the platform logs it in again itself, §11.7), `mailbox_missing`,
  `human_check`, `login_failed` (the platform's last own login of this record version), `manual` (`address_unknown` and
  `login_incomplete`: its owner logs it in).
  Every record of either provider is judged by the same rules, the primary one too (`quota.subscription`, `quota.further`, `quota.program_renewal`, `quota.own_logins`).
  Only towards a hub without `subscriptions.primary_renewal`, which takes no login of the platform for it, the primary Claude record is `manual`.

Towards a hub with `subscriptions.api >= 4` every `quota` item of such a record carries `need {cause, blocker}`; a
record without token that must log in again is reported `unavailable` with its need whenever the need changes
(`login_incomplete` also every 900 s while it lasts), and a record whose own login just ended is measured again at once.
Every reading the usage endpoint refuses with `401` carries the need, judged from the very body whose token was sent, so the need and its `since` last from the first refusal until a reading ends them.
A further subscription whose record version changed (a
login stored by hand, by the platform or by a renewal) is measured at the next tick, not after 900 s, so a reading
without a need withdraws the reported need within seconds.
In both cases only the wait after a `429` (§10.6) holds the
measurement back until it ended.
When that early reading of a new version fails for a passing reason (a transport
error or timeout, a status other than 200, 401, 403 and 429, an invalid document or one without windows), it is tried
again after 30, 60, 120 and 240 s instead of 900 s, until a reading, a `401`/`403` or a `429` settles it; after the
last try the record waits for its round.
A failed reading reports only its cause (`failure`, §10.6) and never a need, so it never reports the withdrawn need
again.
The needs `address_unknown` and `login_incomplete` go only to a hub whose device state says `subscriptions.addresses: true`: with every reading of a Claude record until an address is stored, for a record without a token as `unavailable`.
For a ChatGPT record the renewing device reports them by the record's ID, when it changes, for each new version and `login_incomplete` every 900 s (`quota/program_renewal.py`), as its readings with `family` carry no need.
The hub keeps the need until a reading without one,
names it in `GET /v1/me/subscriptions` and notifies the owner of a new blocker (`subscription.attention`).
The device
keeps since when each record could not be measured: `agent_runner_subscription_unmeasurable_seconds{subscription,
cause,blocker}` (08-monitoring.md section 3), alert after 30 minutes.

The ChatGPT records are judged by the same rule, a person's and an organization's alike (`quota/program_renewal.py`, ADR-1882, section "Built: the need of every login").
The device that renews them reports by record ID towards a hub with `subscriptions.api >= 9`: `quota {owner_id, subscription_id, unavailable: true, fetched_at, need?}` without `family`, an item of its own beside the reading, which carries no `need`.
Every settled reading of the usage endpoint counts at once (`ProgramRenewer.usage_settled`): a `401` names the need, windows withdraw it, and a `403` names none.
After a `401` the login is renewed once before the refusal counts, and the renewed login is read at the next tick.
Every Claude record is handled the same way, a person's own one and the further ones.
Every login is renewed by the device the hub names for the owner, an ordinary runner until a central executor measures (ADR-538 step P2).
Only an answer `400` or `401` of the token endpoint, or a `401` of the usage endpoint for the renewed login, settles that the login is refused.
It is read on in every round of 900 s, and a further `401` renews it again only once the endpoint took its token (windows, or a `403` of a version no `401` refused), or 24 h after the refusal settled (`renewal.REFUSED_AGAIN_S`), so repeated refusals never use up one refresh token after the other.
A login whose access token ends earlier is still renewed 1800 s before that end.
All of this belongs to one version of the record and stays through a restart (`runner.login_refusal`, `quota/refusals.py`): another login that takes its place gets its own renewal, also within the wait after a refused one, and a renewal the hub takes late stays the one renewal of its `401`, also when the login it replaces is read once more meanwhile.
A renewal that was given up, or that a central executor ended other than `written`, leaves no such mark.
The mark of a renewal holds for 24 h, as the one of a refusal: a login first read again later, because another device measured it meanwhile, gets a renewal of its own after a `401`.
A `401` renews only the version it was for: a login that replaced it, and that the device meets only when it fetches the record for the renewal, is read first.
An answer that arrives after another record took the place of the login it was for, also at the same version, says nothing about the new login: that one is neither renewed nor reported because of it, and is read at the next tick.
The same holds when the login is replaced only while the renewal after its `401` is under way, whatever that renewal ends with, also under the same record ID and version and by a login without a refresh token (`renewal.Outcome.REPLACED`); only the wait after a `429` holds on for the owner's Claude login.
An item names no version, and towards some hubs no record ID, so the hub counts it for the login it holds: the record and its version are compared once more when a reading or a need is stored for sending, for every login of both programs.
Once the device has cached a new login under the same record ID, it therefore stores no need of the one before it any more; the marks of a reading go to the record and version that were read.
The comparison knows only what the device has cached: until it has cached the new login, a need for the old login can still reach the hub, and so can one that was stored before and still waits in the outbox of an offline device.
A refresh token the provider calls dead (`invalid_grant`) is removed only from the record it was sent for: another record in its place keeps its tokens, also with the same refresh token, and is marked only for an answer of its own.
A waiting renewal counts as written only when the record at the hub holds both its tokens: a provider may rotate the refresh token alone, and then the new one is merged into the record that was edited meanwhile.
It is never merged into another record that took its place, for both programs: it stays until the owner's list proves its own record gone.
A document without windows ends no mark, for both programs.
A failed own login is kept when it ends, not only with the next round; a write that fails is caught up by the next round.
Its next try counts from the end of the failed one and is set once, so neither the next round nor a restart moves it.
The blocker of the platform's last own login and the time of its next try stay through a restart as well.
One rule for a `403`, for both programs and also after a restart: it keeps the need of a `401` for the same version, and it withdraws the need of another version.
A renewal that failed for any other reason (a network error, a timeout, `429`, `5xx`, any other answer, a hub that is not reached) reports no need, and what was reported before stays (`renewal.Outcome`); the hub is told only that the reading failed (`failure: "provider_error"`, §10.6).
The login is then read and renewed again after 30, 60, 120 and 240 s, and after that with every round of 900 s, never only after 24 h.
Those early tries come once until a reading settles, so a longer outage starts no second sequence.
A `403` alone starts no login of the platform itself (§11.7), also where a mailbox exists.
The metric counts that time as well, from the first `401` on (`renewal_failed`, blocker `none`), until a reading settles.
A record that does not open in a read (its key is missing) withdraws nothing.
Where the device reads the quota, only a settled reading of the current version withdraws a need, so neither a restart nor a new login the endpoint refuses as well ends it.
Towards a hub with `subscriptions.api` 8 or 9 that is the primary ChatGPT record alone.

### 10.7 Fallback, exhaustion and waits (ADR-081 sections 1–5)

**Decided by the hub** (KONZEPT [E-73](../KONZEPT.md#e-73),
[ADR-818](../adr/818-the-hub-chooses-the-subscription-of-a-session.md) §2, §3, §6): the cost classes and the
crossing rules, the required model's access, the exhaustion of an access, the order, the hosted orchestrator's
organization, the waits and the moves of running sessions.
The rules and their values are those of ADR-081 §1 to §5,
unchanged, and are specified with the hub (`agent_hub.models.access`, `models.limits`, `models.moves`,
`models.occasions`; 03-api.md `sessions[].access`, `access_observation`, `access_refused`).
This section describes
what the runner does: it carries the order out and reports facts.

- **Cost classes, order, required model, hosted orchestrator.**
  Not on the runner.
  `sessions[].fallback` and
  `sessions[].model_consent` are inputs of the hub's decision; the runner reads neither.
  A session the device state
  does not list yet - a subagent starts right after its `subagent.request` - starts on the order the registration
  answer named for it (`child_access`) and on nothing else: no entry of its parent or of its task stands in for a
  decision (the former stand-ins of HOT-31 ended).
  `sessions[].model_required` (optional, default false; anything
  but a boolean fails the step) marks `model_id_pref` as a model a person chose - the session's requested model that
  its request named, or a person's model of the task (`agent_hub.models.access.REQUIRED_MODEL`) - or the base's
  `review2_model` the hub put in place of a request's preferred Review 2 model (ADR-1882 amendment of 2026-12-23),
  which a child placed here then runs over its request's `model_id` (`subagents.remote.decided_model`): the runner never
  replaces it, and its check refuses an ordered access whose catalog does not serve it (`model_not_served`).
  A role
  model or an executor model the hub chose (ADR-1012 §4) is a preference: named as `model_id_pref` without
  `model_required`, like the owner's default.
  A subagent's own `model_id` is required the same way; the registration
  names it to the hub (`child_model`), and the child runs the model the answer's `child_model` names - that one, or the
  base's `review2_model` the hub put in its place (ADR-1882 amendment of 2026-12-23).
  A subagent that names none runs the task's model - required only when a person
  chose it; in an orchestrator task the executor model, a preference - and the hub decides its access for that model
  and names it
  with the order (`child_model {model_id, required}` of the registration answer, kept with the order in
  `model.orders` until the device state lists the child), and `subagents.controller.child_desired` and a resume
  before that (`prompts.resume.desired_of`) take it; an answer that names no model starts the child on its program's
  default, also when its request named one (rule E-76, ADR-1027 amendment of 2026-12-29).
  Once the device state lists the subagent, its resume runs the model of its entry, also when its request named another one: whether a model still runs is the hub's decision (`prompts.resume.child_model`, rule E-76).
  The hub may name the model of such a subagent as the one of its task owner's setting for
  subagents instead (`child_model.source` `subagent_setting`, ADR-1032; 03-api.md §8.3): a required model like the
  task's, which the runner starts the child on in the same way.
  It decides nothing about it: when the hub ordered
  no access for that model, the child fails at its start with the order's reason, and the runner fails the
  `subagent.request` with a sentence that names the model, the setting, that reason and the two ways on
  (`model.orders.setting_failure`, the operation's `upstream_error` with that message).
  The setting is no part of
  the session environment of §10.3: `CLAUDE_CODE_SUBAGENT_MODEL` and the other model slots stay as they are, and the
  agent's own helper tools stay disallowed (ADR-1032 §7).
- **Exhaustion and limits.**
  The runner keeps none.
  A gateway `usage` record with status `401`, `403`, `429` or
  `402`, or with `refusal: "model_not_in_plan"`, goes to the hub as the outbox item `access_observation {session_id,
  seq, status, at}` (`model.orders.observed`; with `model_not_in_plan` also `model`); the quota polls (§10.6, §10.8)
  send their readings.
  A record the gateway answered itself (`gateway_refusal`: its turn gate's `403`, its budget's `429`, §10.2) is no answer of the provider and goes to the hub as no `access_observation`.
  A `401`, `403` or `402` of a further subscription also names the record version the session's gateway held when the guest journaled the answer (`record_version`, only to a hub with `model_fallback.api` ≥ 5; ADR-818 §6 amendment 2026-12-14).
  The runner keeps per session the version of the record its gateway was provisioned with, the wall time of that provisioning and the version of the same record before it (`model.orders.provisioned`, `version_at`); an answer journaled before the provisioning of the current version names the former one.
  The guest's journal time and the host's provisioning time are two clocks, and a request sent with the former token just before the provisioning and answered after it names the new version: the version is a measurement, not a proof.
  The runner measures and judges nothing: the hub decides what a refusal of each version means (ADR-818 §6: a refusal of the current version within 180 s of the record's write blocks nothing).
  The streak of 3 `429` within 300 s, the mark of 900 s, the block after `401`/`403`, the
  deferral of 300 s, the 60 s grace after a provisioning, the week of a required model's family (ADR-641 §6), the
  6 h of a refused model and the 120 s of a `402` of a per-device DFX key are applied by the hub (`hub.access_limit`,
  ADR-818 §6).
  The runner marks nothing; the table `runner.access_limit` is neither read nor written
  (02-data-model.md).
  What stays is measurement (`quota.after_limit`, ADR-818 §10): after a `429` of a session on a
  subscription access the device that measures that access - the owner's own subscription and a shared further one
  on the device `quota_poll_owners` names - brings the next poll of the access forward
  and runs one round of the task `quota` at once, so the reading leaves with the items of the polls (`quota`).
  At most one such read per access per 60 s, none before the wait the usage endpoint demanded
  after its own `429` (`max(Retry-After, 300 s)`) and none for a record whose token the endpoint refused; a read
  the endpoint did not answer is asked for again every 60 s until it answered, a request of the access succeeded or
  900 s passed since the `429` (log `runner.quota read_after_limit key=…`).
  The access is the subscription that served that very request (`model.served.of_request`, ADR-103 §1), for either program: a late answer of a request from before a change of the subscription hastens or ends no read of the one the session runs on by now, and a request whose subscription is not known changes nothing.
  The gateway's own `429` of the daily budget (`gateway_refusal`) is no limit of the provider and brings no read forward.
- **Wait.**
  An order with `wait {until, dfx_choice}`: a new main session starts on the access the order names and is
  suspended before its first prompt (`runner.model_pause`, kind `wait`, with the hub's `until` and `dfx_choice`); a
  new subagent session fails with `model_quota_exhausted`; an order without an access fails the session with the
  hub's reason (`model_access_unavailable`).
  The hub wrote the wait of the session with its order
  (`hub.session.wait_until`, `dfx_choice`, `wait_at`); the runner sends no `session_wait` for a model wait (the item
  stays for the wait on GitHub quota, cause `github_quota`, and for the continuation after a model error, cause
  `model_retry`, below).
  The hub may also order a wait while the ordered access is usable: the urgency rule holds a main session on the organization's subscriptions while their free figure is below the threshold of the task's urgency (`cause.reason` `urgency_hold`, ADR-1148 §5; the switch `urgency_quota_pause` of `src/agent_hub/features.json`).
  The runner carries out such an order like every wait and reads neither the reason, a threshold nor a figure: it suspends the session with `model_quota_exhausted`, holds its prompts, and continues an interrupted turn with the sentence of an available access once the order names the access without a wait.
- **Running sessions** (reconcile step `model_fallback`, after `billing`, on every desired state and every 5 s; one
  run at a time per daemon – a run that starts while another is still working waits for it, so two runs never pause
  or resume the same session concurrently).
  The occasion to act is the session's access order:
  a new order of the kind the session runs on is provisioned in place by the gateway renewal
  (`model.gateways.ordered_target`: another subscription of the organization, or the owner's record after one; the
  model stays, and the session's row then names the access it runs on - `runner.session.model_label` and
  `model_key`, `gateways.taken` -, so the continuation sentence and its next pause never name the former subscription;
  the usage of each request names the record that served that request, also the former one for a request it still
  served, §6.2 "Served by"); an order of another kind pauses the session like a credit pause (`runner.model_pause`, kind
  `switch`; interrupt, suspend under the deliverer's lock) and resumes it at once on the ordered access after the
  runner's check - also when the catalog of that kind does not serve the session's required model
  (`ordered.outcome`: `Unserved`, told apart from an order without an access): the session never keeps running on
  the access the order left, its resume reports `access_refused` (`model_not_served`) and takes the hub's next
  order; an order with a wait suspends it with `error_code` `model_quota_exhausted` and the hub's
  `wait_until` and `dfx_choice` in its transition (sent only to a hub with `model_fallback.api >= 1`); an order
  without an access, and an ordered access the check refuses (`access_refused`), are withdrawn at once.
  The pause
  ends when the order names an access without a wait; the runner computes no release time of its own.
  A session that
  was interrupted then receives one fixed continuation sentence, rendered from the order's `cause.former` and nothing
  else, with the subscription and the API key named as the registry names those of the session's provider family (`model.fallback.names`): "The platform switched this session's model access from <from> to <to> because <from> is used up until
  <time>.
  Continue the interrupted work."
  (`why: exhausted`, the hub's release time), "… because <from> was removed.
  Continue the interrupted work."
  (`why: removed`), "The platform switched this session's model access from <from>
  to <to>.
  Continue the interrupted work." for any other cause, or "The model quota is available again.
  Continue the
  interrupted work." when it continues on the access it ran on.
  A
  subagent session is never paused: an order of the same kind is provisioned in place, and without one its turn ends
  on the provider's refusal and is continued once its order waits no more (model rate limit, below).
  While its order
  waits - no access, with the hub's `until` - its gateway keeps the access it runs on, because that is what the
  continuation runs on.
  An order of another kind is carried out in place where the same gateway upstream serves
  both kinds - the owner's own subscription, the own API key and a subscription of the organization
  (`model.gateways.IN_PLACE`): the ordered access is provisioned into the running gateway after the runner's own
  check, the model stays, and the session's access kind, label, binding and order `seq` follow (`order_in_place`).
  DFX access goes through another upstream: the hub never orders a running subagent onto a kind its gateway cannot
  take in place and orders a wait instead (ADR-818 §6).
  The runner takes a subagent's access away - and ends it
  with `model_access_unavailable` - only for an order it cannot carry out in place: no access and no wait, a check
  of its own that fails (unless its refused turn is still continued, "A removed own record" below), or such a kind arriving all the same; it never keeps the former token silently
  (`model.gateways.ordered_target`).
  A session
  without an order - a hub that sends none, or a session the device state does not list - is left as it is.
  A credit
  pause comes first.
  The audit `session.model_switched` and the notification `model.switched` of the task's owner are
  written by the hub with its order (`agent_hub.models.moves`); the runner writes neither.
- **A removed own record** (§2.6, ADR-081 §4 point 9).
  The runner withdraws the token of a record its owner removed
  from the gateway at once (the cache listener, and the renewal for a purge it missed): a removed credential is
  never kept, whatever the hub's order says at that moment.
  It picks no replacement.
  A running main session
  (`working`, `idle`) whose order names an access is paused (`switch`) and resumed on the ordered access after the
  runner's check - while the order still names the removed record, the check refuses it (`access_refused`) and the
  resume waits for the hub's next order; an order with a wait gives a `wait` pause.
  Without an order, with an order
  without an access, for a subagent and for a session that is still starting the session fails with
  `model_access_unavailable`.
  A subagent that is `idle` on a refused turn the platform still continues is not ended (`model.gateways._rests`, ADR-4686): its gateway is emptied all the same, and neither its turn nor an instruction behind it goes on (`access.Provisions.resting`).
  The same holds when a shared release ended or the runner's check refused the order.
  The hub's next order decides: an access is delivered in place and the turn goes on once the guest confirmed it, a wait keeps the subagent, and an order with neither ends it.
- **Model rate limit** (FIX-02, `model.retry`, in the same daemon task): a session (main session or subagent) whose
  turn Claude Code ended with `StopFailure` `rate_limit`, `overloaded` or `server_error` (guest `session.state idle`
  `stop_error`; since 2026-12-11 also a class that is missing or `unknown` while the hook's error text names an HTTP
  `429`) is continued by the platform after 10 s, 180 s and 600 s - never before the provider's `Retry-After` of the
  refused request (counted for at most 8 days, `LIMIT_WAIT_S`, the bound of the hub's mark as well) (the guest's `usage` record, `retry_after`; `runner.turn_retry.not_before`; only the turn's last refusal counts:
  a later answered request of the session - status below 400, no `Retry-After` - forgets the noted wait
  (`retry.answered`), otherwise it is kept in memory until the turn ends, so after a daemon restart only the own wait
  counts) while the session stays on the access of the
  order the refusal came under (`not_before_seq`: the order the gateway holds, else the newest one the device state
  lists, else the first one seen after the refusal): only a newer order - also a move to another access of the same
  kind in place - releases it, and the continuation is due at its own time on the new access, or for a subagent at the
  end of the wait that order names; the same or an older order keeps it - at most three continuations until a turn
  ends normally; a `rate_limit` then every 15 minutes (`limits.PROBE_S`, the time for a release the runner does not
  know) for up to 8 days, the longest limit of a subscription -
  with the sentence "The model provider refused the last request for a while (rate limit or overload), so your last
  turn ended early.
  Continue the interrupted work where you stopped." and the platform's sender line
  (`runner.turn_retry`).
  A turn the second program ended as failed has the same error classes, read from the error its app server names (`agent_guest.codex_stdio.stop_error`), and the same `StopFailure` record; only a program that ended or broke its protocol fails the session (`agent_exited`).
  Towards a hub with `model_fallback.api` ≥ 6 the hub's schedule `model_fallback.retry` holds instead of these waits and counts (ADR-4686).
  Each attempt waits `after_s` and the session's own part of `spread_s`, added after the provider's `Retry-After` and the end the order names; the last wait repeats until `attempts` of the error class.
  A class counts its own continuations since another class refused the turn (`runner.turn_retry.attempts_before`), and the largest of the numbers bounds all of them together.
  The same rows of refusals are bounded by time (`within_s`): their ends are stored with the refusal that begins them (`chain_until`, `class_until`, `login_until`), so a restart moves none.
  Neither a wait nor the provider's `Retry-After` puts a try behind such an end: the last one starts there, and its refusal ends the continuations.
  The end the order names is followed past it.
  Towards a hub without `within_s` the numbers alone bound them.
  A continued turn that ran `worked_s` starts the count and the times anew.
  After a rate limit the sessions of the device on one access share one answer (`pace`): while one continuation is younger than `answer_s` the others stay due, a refusal holds them for `refused_s`, and one that goes on frees them, each at its own place in the first spread.
  A session is held for a refusal at most the longest `after_s` past its own time, and never when a person's prompt waits.
  The same holds for the main sessions whose wait of the access order ended.
  The runner reports the end of a hold once as the new time of the continuation (`retry.report_hold`), so the task goes on showing that it waits.
  `get_subagent_result` names the same time to a parent on the device (`runner.turn_retry.held_until`), and none once it passed 60 seconds ago, as the hub does for a parent on another device.
  It continues on the same access and ranks nothing (ADR-818 §6).
  A **subagent** whose turn ended with `authentication_failed` is continued the same way: a renewal revokes the former access token at once, and the turn goes on once the gateway holds the new token or the hub's order names another access.
  The hub orders how often and after which waits (KONZEPT E-76): by its one schedule `model_fallback.retry` (ADR-4686), and a hub that sends none by `model_fallback.child_login.backoff_s` of the device state (10, 180 and 600 s; contracts/changes/CHILD-LOGIN-RETRY.md).
  Without either order the runner continues no such turn and logs `decision_missing field=model_fallback.child_login`.
  A continuation the hub ordered before it stopped ordering them is still carried out once, at its own time and never before the end of the wait its access order names.
  A restarted daemon no longer knows that own time and takes the stored one, so the turn then goes on at the former end of the wait at the latest.
  With the hub's schedule the waits go on at the longest one up to the attempts of the class, and `retry.align` starts the turn already at the first wait after the gateway of the session got another credential (`revocation.renewed`, ADR-4686).
  No time goes to such a hub, which tells the person who can sign in; a hub without the schedule gets the time.
  The provider's `Retry-After` holds such a turn only towards a hub without the schedule, because it says nothing about the sign-in.
  Before the first device state after a start of the runner the turn stays open undecided (`runner.turn_retry.undecided`); once that state is there it is scheduled or ended.
  These continuations are counted apart from those after the other errors, both until a turn ends normally, so errors that alternate end as well (runner migrations `20261231100500_turn_retry_login` and `20261231193500_turn_retry_login_attempts`).
  The continuation follows a wait of its order, and after the last one the subagent fails as before.
  Its prompt says "The model provider refused the login of the last request, so your last turn ended early.
  Continue the interrupted work where you stopped."; a main session is left to `model.revocation`.
  A person's waiting prompt or
  an ended session drops it; while a credit or model pause holds the session it stays due.
  A model pause counts the
  idle session as interrupted, so it continues the turn with its own sentence when the pause ends (and marks the
  retry handed over, so the turn is not continued twice; the same after a renewal sentence); after a credit pause the
  retry continues the session itself.
  Towards a hub with `model_fallback.api` ≥ 4 the retry reports its time as the
  item `session_wait` with the cause `model_retry` and `null` once nothing is due any more (continued, handed over,
  dropped, given up), so the task shows `blocked/model_retry` ("continues by itself at 14:05") instead of an idle
  session that seems to need a person; that report holds no prompt (FIX-02, later change 2026-12-11).
  The `idle` transition of a turn the model provider refused carries the class as its reason (ADR-4581, `agent_runner.sessions.journal.MODEL_STOPS`): `model_rate_limit`, `model_overloaded`, `model_server_error`, `model_authentication_failed` or `model_billing_error`.
  The runner reports that transition before the wait of its continuation, so the hub expects the report of the wait for 60 seconds before it names a stop nothing continues (`needs_decision/model_refused`).
  A person's prompt that the guest accepts first drops the continuation: it starts a turn anyway, and when that turn ends on a model error again, it is continued in its turn.
  Every other prompt of the platform (the wake of a finished subagent or operation, a notice, an obligation, the order of a merge conflict, the driver of a working mode) waits while a continuation is due (`prompts.queue.continuation_due`, ADR-4686), because the provider would refuse its turn as well.
  One that was already on its way when the turn was refused takes the turn on and keeps the count, so a further refusal does not start with the shortest wait again; the end of a credit or model pause starts it anew.
  The instructions behind a subagent's refused turn stay in the queue.
  `get_subagent_result` answers `idle` with `cause` for a local subagent whose refused turn is still continued (`subagents.retries.turn_refused`).
  A subagent's turn ended this way
  stays its instruction's turn (no `agent_exited`, no ping; the continuation bounds nothing); instead of the subagent
  being stopped, its continuation waits while its order waits - not before the hub's `until`, and at its own backoff
  time again once the order waits no more (`retry.align` at every run of the step) -, and when the platform gives up
  the turn ends and the subagent fails as before.
  The
  continuation keeps the person of the turn it continues for the audit, like the other continuations below: it
  takes the session's `turn_actor` when it is handed over (`credentials.acting.continue_turn`; for a typed turn its
  writer with the typed flag) and is stored with that person (`runner.platform_prompt`, cause `retry`); its access
  follows the task, as for every turn (KONZEPT E-72, ADR-636).
- **Continuation keeps the person** (HOT-28, ADR-070): a continuation the runner writes itself – the sentences above
  and the continuation after a credit (`billing.pause`, ADR-062 section 6) – is no new instruction, but it continues the turn of one.
  The pause
  records the acting user of the interrupted turn (`model_pause.actor_id`, `credit_pause.actor_id`: the session's
  `turn_actor` then) and whether that turn was typed (`actor_typed`, runner migration `20261210131328_continuation_actor_typed`);
  the prompt is stored with both (`runner.platform_prompt`) before it is handed to the guest, and its
  `prompt_accepted` makes that person the acting user of the continued turn (once, only for that session) - the
  continuation of a typed turn a typed turn again, so its writer is never a co-author or passed on (ADR-636 point 5) -
  so the operations after the continuation name the same person in the audit as before -
  also after a restart of the daemon.
  Which connections they use follows the task, never that person (KONZEPT E-72,
  ADR-636: the task owner's records, the owner's GitHub connection only where released).
  A turn without acting user
  stays without one.
  The person is remembered from an earlier turn, so it is checked again when the continuation is
  stored (`credentials.acting.still_acting`, ADR-070, ADR-089): only a person whom the verified log still gives
  `wg:write` on the session's workgroup - or a support person while the workgroup is released to support with
  `write` (ADR-096) - is kept; anybody else is stored as nobody (NULL).
  The same check applies to the conflict watch's
  notice and its rounds, the instruction of a merge obligation and the read of a pull request's outcome (`contexts.outcomes`) - the moved-target check no
  longer runs on the runner, the hub runs it since ADR-1316 P9b (`agent_hub.movedtarget`, notice kind `moved_target`) -, and to
  the person who chose a working mode: its driver holds the mode - no step, no operation, no
  wake - until the hub switches it off (`chooser_left`).
  The sender line stays the platform's
  (`agent.dfx.swiss instruction from: the platform (not a person): …`).
  The outbox audit `session.continued`
  `{cause: credit|model, continuation_id, triggered_by}` names the person the continued turn is attributed to after
  that check (null: none);
  `continuation_id` is the ID of the continuation prompt (HOT-41: no audit detail key names a prompt).
- **Refused access** (HOT-26, ADR-092 §5, `model/revocation.py`).
  A gateway `usage` record with status `401` of a main
  session on a `subscription` access goes to the hub as an observation (above), and the runner notes the session as
  refused – in the daemon's memory: time, provisioning stamp, access label, never a token; log `runner.model
  access_refused session_id=… access=…` – and holds its prompts from that record on (`billing.pause.deferred`).
  A
  `2xx` of the session ends the note (`access_answered`).
  **The hub decides what the session runs on** (ADR-818 §6):
  it keeps the order (the owner's own subscription whose record is being renewed) or sends another one.
  When the
  order names another access, a wait or none, nothing is renewed in place: the note is settled
  (`access_renewal_given_up reason=ordered`) and the order carried out as for any session.
  While the order stays, the
  runner executes it without a person: once the session is `idle` and its credit allows it, the run renews the
  provisioning (`model.gateways.refresh`: the renewed record or file of the ordered access, never another one) and,
  when a valid access is there (a stamp other than the refused one, or a provisioning at most 60 s before the
  refusal), registers the sentence "The platform renewed this session's model access; the last request was refused
  with the former access.
  Continue the interrupted work." (prompt ID stable per refusal and try; log
  `model_continued … cause=renewed`); the held prompts follow.
  The audit rows `session.model_switched` of the causes
  `renewed` and `model_unavailable` are the hub's. Given up (`access_renewal_given_up reason=tries|no_access`, the
  error stays visible and the prompts are delivered) after 3 continuations without a successful answer or without a
  valid access within 300 s; the notes of ended sessions are dropped.
  A shared subscription whose token expired or
  was refused is fetched from the hub before an order for it is carried out again (at most every 60 s; while the hub
  has nothing newer the check refuses the order, `token_expired`), and the guest removes Claude Code's own login
  file `home/.claude/.credentials.json` at every create, resume and restore, so neither a missed hint nor a kept
  sandbox brings an old token back (ADR-092 §5).
  A restart of the daemon drops the notes (the session stays as it
  is).
  Subagent sessions and `api_key`/`platform` sessions are not noted.
  No `runner.model_pause` row, no suspension.
- **Model not in the plan** (HOT-26, ADR-081 §4 point 8).
  A `usage` record with `refusal: "model_not_in_plan"` (any
  status, typically `429`) goes to the hub as the observation `model_not_in_plan` with the refused model; the hub
  keeps for 6 h that the access does not cover the model (`hub.access_limit`) and decides.
  The runner remembers no
  access as not covering a model and picks no other one (log `runner.model model_refused session_id=… access=…
  model=…`).
  A refusal of the session's own model notes the session as refused (prompts held).
  When its next order
  names another subscription of the organization, the renewal provisions it in place and the session is continued
  with "The platform moved this session to a subscription that serves <model>; …".
  When the order waits (no
  subscription covers the model) or names another access kind, the order is carried out as above.
  The session keeps
  its model throughout (never another model).
  Without either within 300 s the refusal is given up as above.

### 10.8 Quotas of the operator's subscriptions (ADR-081 section 6)

- The operator's subscriptions are further subscriptions with `use: pool`: the measuring device reads each like every further subscription (§10.6), and `quota` carries the reading.
  The hub derives the state of a subscription from the windows and from its own limits (`hub.access_limit`).
- No device polls or reports a token file since 2026-12-27 (ADR-538 §5a).
  The outbox item `operator_quota {at, subscriptions: [{name, state, readable, windows, limited_at, until, fetched_at}]}` was the snapshot of a device's token files; the hub accepts it from a runner before then and drops it.
- `GET /v1/orgs/{org}/quotas` (03-api.md §4.3) says whether the organization may use the operator's pool (the permission alone, which says nothing of a released subscription): the web shows that in the section "Model access and quotas" of the page "Model access" (ADR-642), the agent tool as `agent-platform quotas --org`.
  The subscriptions themselves are rows of "My subscriptions" (`shared`, ADR-703); no count is made of them here (ADR-091 §3b).

### 10.9 DFX key on organization devices (ADR-081 section 7, idea 46 case 3)

- **Issuer**: a platform device whose runner has `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE` (0600, platform
  devices only, never logged or sent) announces `dfx_key_state {issuer: true}`; the hub elects the online issuer with
  the smallest device ID and lists `dfx_keys.requests` (`{request_id, org_id, device_id, device_kem, headroom_usd}`:
  one per active org device of a non-exhausted organization without a key, only while billing is active; a request
  without headroom is not listed) and `dfx_keys.keys` in its device state.
- **Issuing**: per request the issuer deletes a key left over for the same request (by name), creates one key named
  `dfx-` + the whole request ID (the first characters of a UUIDv7 are its time part and would not tell requests
  apart) with `limit` = `min(headroom_usd, cap)`, at most the room left of the day (below), seals it with HPKE to the
  device's `device_kem`, signs the envelope with its device signing key, forgets the key and sends `dfx_key_issued`.
  The issuer keeps at most one live key per organization and device: a request for a pair that already has a live key
  is not answered.
  It keeps at most `AGENT_RUNNER_DFX_KEY_MAX_PER_ORG` (50) live keys per organization and
  `AGENT_RUNNER_DFX_KEY_MAX_KEYS` (1000) keys in total, those being revoked included until they are deleted, by the
  issuer or at the provider (orphan sweep, below); further requests are refused.
  It touches only keys whose name starts with `dfx-` (any other key of the provider account is
  never read, changed or deleted).
- **Orphan sweep**: keys named `dfx-…` that the hub lists neither as a request nor as a key (left by a crash, a
  failover or a key the hub forgot) are deleted by the issuer, so no key outlives its listing.
  The sweep also forgets
  every key the issuer issued that the provider no longer has (deleted by another issuer or by hand; a read of the key
  answers `404`), so it no longer counts against the issuer's bounds.
- **Org device**: accepts the envelope (`dfx_key_held` of its device state) only when the signer is a platform device
  certified in its verified platform log and the header names this device, its KEM key and an organization it serves;
  keeps it sealed in `runner.dfx_key` and opens it only to provision a `platform` session.
  Its usage items carry the
  origin `platform` and are not charged by the hub (the provider's figures are, below).
- **Measuring**: every 60 s the issuer reads each listed key's spend and sends the provider's cumulative figure
  `dfx_key_usage {key_ref, org_id, device_id, spent_micro_usd, at}` and sets `limit = spent + min(headroom_usd,
  AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD (5))`.
  A new key's limit and every raise above the highest limit counted for
  the key count against `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY` (500) per UTC day of the issuer (`sync_state`
  `dfx_key_granted`; a raise counts before the change, and a lowered key raised back counts nothing; the highest
  limit counted for a key is known per daemon, so after a restart a raise counts above the key's limit at the
  provider): beyond it a request is refused and a raise takes only what is
  left, until the next day.
  Each platform device with the management key is an issuer with its own bounds.
  `disabled` switches the key off at the provider, `revoke` reads the final spend, reports it and deletes the key.
  The
  credit pause of ADR-062 §6 acts on an org device's `platform` sessions; sessions on own access there are never
  touched.
- **Accepted limit**: the hub learns a key's spend only from the issuer's poll, so a key may spend up to its limit
  between two polls (at most one poll interval of overspend per key, bounded by its headroom) before it is disabled
  or its limit is lowered; that spend is booked at the next report.
- Operator subscriptions stay on platform devices; no token of the pool reaches an org device.

## 11. Credentials, device requests, subscription login (ADR-011)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)): every device
> request of this section that needs a credential (`claude.login`, `credential.check`, `mailbox.check`,
> `github.connect`) is answered by the central executor, never by a runner device of the
> platform; such a device holds no credential record.
> `telegram.link` (ADR-706) also needs a credential, so ADR-538
> already places it there ("every device request of that kind", §4); only its package step (a §2 row and an entry in
> P4) waits for the owner's decision (options A and B of ADR-706: a named, open deviation until then, or holding the
> bridge back until the central executor exists), and the open deviation of ADR-706 ends at the latest with P6, whose
> strip removes the credential cache.
> Devices of an organization are the recorded exception of
> ADR-538 §6 until open decision D-538-1.
> This section describes the state built today until the packages P2–P6 of
> ADR-538 change it.

### 11.1 Device request handling

`request` hint → fetch, verify (§2.4), decrypt, process by kind; respond with encrypted, signed responses
(`seq` 1..n).
Expiry 15 min (12 hours for `terminal.attach`, 10 minutes for `telegram.link`, `EXPIRY_BY_KIND`); at most one active request of each kind and slot per user per device (the hub keeps one `telegram.link` per user on any device, `03-api.md` §4.10; KOR-73, ADR-100
§2: the slot of `claude.login` and `program.login` is the `subscription_id` of the decrypted body, so logins of different subscriptions run
side by side; the slot of `process.profile` is its `vm` and `target`, ADR-465; at most 200 slots per user and kind -
`MAX_SLOTS`, the subscriptions a user may hold -, a further root is `busy`).

`github.release_review` (`agent_runner.github.release_review`, ADR-1821 section 7) gives the GitHub approval of a release of DFXswiss/agent with the platform's GitHub App, in the name of the person who approved it with their passkey.
Only a central executor carries it out (E-62): a device no valid central certificate names (`central.role.current`) answers `failed` `forbidden` without an outcome, before it reads anything.
The central executor refuses a request that an agent or a session signed, parses the release text strictly (`github.release_text`), verifies the passkey SSHSIG over exactly this text for the RP ID and origin of its own `hub_url` (`crypto.deploysig.sshsig`, a checked copy of the hub's module) and checks the expiry.
It opens the App record `dfx-agent` of an organization the person is an active member of, by the verified log (`credentials.acting.opened_for_release`); no personal record is used, neither the person's nor the operator's.
It then asks the hub every 10 seconds, for at most 10 minutes, whether it may write (`POST /v1/device/requests/{id}/release-review`, [03-api.md](03-api.md) §6.1), and compares the approvals the hub keeps with the App's bot account.
Every answer before a write must name the SHA-256 of the text in the body as `release`; another, a missing or a malformed value ends the request `review_invalid` without a write, so the pull request and the commit written are those of the release whose passkey approval the hub verified.
Only when the hub lets it, it submits one review `APPROVE` with that head as `commit_id`, its only request to GitHub about the pull request; the answer to the question is used for 10 seconds and the write ends after 30, the opening of the record and the App's token included.
That the executor, when its first question does not settle it, learns the hub's answer and the kept approval by asking again on a timer is a defect against [E-105](../KONZEPT.md#e-105).
The hub's facts confirm the review; after an unclear answer it writes again only when the hub lets it, which bounds the writes to 3, and after an answer that names the review as made never.
Such a review is `given`, whatever the hub answers afterwards, except for an account that may not push (`review_no_access`).
It answers `done` with the outcome, which it also posts beside the sealed response; its slot at the runner is the release text (at the hub the release request), and every runner of the release announces the feature `github.release_review`, which the hub uses only for a central executor.

`github.person_act` (`agent_runner.github.person_act`, [ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)) carries out one act of a person on GitHub through that person's own connected account: `merge`, `ready`, `approve`, `close`, `reopen`, `rerun` or `dispatch`.
Only a central executor carries it out (E-62); any other device answers `failed` `forbidden` before it reads anything.
It refuses a request an agent or a session signed (`act_invalid`) and a body that is not exactly the form of its act.
An act an agent asked for reaches it signed by the person like every other one, because the person's browser signs it with the confirmation.
A `rerun` with `failed_only` runs only the failed jobs again.
The merge of a release of DFXswiss/agent carries the approval of the release text, which it verifies as `github.release_review` does and which must name exactly this pull request, head and a merge commit; no other act carries one.
It opens the person's `github` record; a GitHub App's record and the operator's account are never used.
It then asks the hub whether it may write and names the account and the signature of the record it opened (`POST /v1/device/requests/{id}/person-act`); the hub gives one permission per request and names the act, which must be the one of the body.
When GitHub named no account for exactly this record yet (`account_unconfirmed`), it asks GitHub once with this token (`GET /user`), hands the answer to the hub as `credential.check` below does, and asks for the permission again.
While the hub reads a pull request outside the kept repositories anew (`read_awaited`), it asks again every 2 seconds for up to 30 seconds, and then ends the act `act_stale` ([ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)).
A draft the hub names to mark ready must be the `node_id` of the body, which only a merge and `ready` carry, and GitHub's answer must name the pull request of the act before it is merged.
GitHub pins the head of a merge and an approval only: `ready`, `close` and `reopen` take the pull request as it stands then, and a draft stays ready when GitHub refuses its merge.
Then it writes the act within 60 seconds, a merge with the head pinned and a draft marked ready first, with no read before or after it (E-93).
A lost answer is never followed by a second write.
It answers `done` with the outcome, which it also posts beside the sealed response: `done`, `act_not_connected`, `act_no_access`, `act_refused`, `act_stale`, `act_invalid` or `act_unclear`.

`credential.check` with the kind `github` (`agent_runner.github.account_check`, [ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)) proves whose GitHub account a person connected.
Only a central executor carries it out; any other device answers `failed` `forbidden`.
It opens the person's `github` record, never a GitHub App's record or the operator's account, sends one `GET /user` with that token and hands the number GitHub names and the signature of that record to the hub (`POST /v1/device/requests/{id}/github-account`).
The number the record itself names plays no part.
It answers `done {valid: true}`, `done {valid: false}` when GitHub refuses the token, and else `failed`; no token, number or login is logged or answered.

### 11.2 `claude.login` – setup-token relay (default)

1. Create temp dir `$AGENT_RUNNER_HOME/tmp/login-<id>` (0700) with its own `CLAUDE_CONFIG_DIR`/`HOME`; existing
   profiles are never read or written.
2. Start `LOGIN_ARGV` in a PTY with an allow-list env and `BROWSER` set to a helper that keeps the program from opening
   a browser on the device (it writes the URL to `url.txt`, which the relay does not read) (pattern of
   `account_login._write_capture_helper`).
   The URL handed to that helper redirects to `http://localhost:<port>/callback`
   and is not relayed.
   Wait ≤ 30 s for the code page link on the screen: the non-empty rows after "Browser didn't open?
   Use the URL below to sign in" (`login/setup_token.py`; empty rows directly under that label are skipped) up to the
   next empty row or the input field "Paste code here if prompted", joined, and only once that input field is drawn
   below the link (as in §11.6).
   The program runs on the host and is looked up in the runner's `PATH`: Claude Code is a
   host prerequisite of a runner device that still runs the login (`runbooks/runner-installation.md` §1) until the
   strip of ADR-538, checked by `agent-runner doctor` (`login_cli`) and reported as left over by `hardware_only`.
3. Response 1: `{step:"authorize", url}` with that screen link.
   The user opens it in their own browser, authorizes,
   copies the code.
4. Follow-up request (new request ID, same kind `claude.login`, header `follows` = original request ID, `04-crypto.md` §4.5): `{code}` → typed
   into the PTY.
5. Read the token from the program's **screen** (below), validate format, build the `claude_subscription`
   credential record (CK), `PUT /v1/device/credentials/{owner}/claude_subscription`, response 2
   `{step:"done", email?}` (`email` only when the CLI reports it; optional); responses carry `final:true` on the last
   message; wipe the temp dir.
   Timeouts → `{step:"failed", code}`.

The provider's profile refuses a setup token, so nothing but the request can name its account.
The root body therefore carries `email`; without it the login ends `upstream_error` before the program starts (log `refused reason=no_address`, §11.8).

**Further subscriptions (KOR-69, ADR-090 §2).**
The root body may add `subscription_id` (the further subscription to
fill; a new ID creates it), `name`, `note` and, for `automatic`, `email` (the address to sign in with instead of the
mailbox's).
With `subscription_id` step 5 reads the current record (`GET /v1/device/subscriptions/{id}`), keeps its
`name`, `note` and `use` unless the request names them, and stores `{token, email, kind:"setup_token", …}` with `PUT
/v1/device/subscriptions/{id}` (`credentials/subscriptions.py`); the ID of the owner's primary record logs that one
in too, stored with `PUT /v1/device/credentials/{owner}/{kind}` (ADR-1882 as amended on 2026-12-29).
A malformed field ends `upstream_error` before the program starts.
The runner announces the
feature `subscriptions`, so clients send these fields only to such a device - but only while its login program
(`LOGIN_ARGV`, by default the same `claude` as `SUBSCRIPTION_LOGIN_ARGV`) resolves in its `PATH` as the login resolves
it (`sync.ws.login_ready`, the program and lookup of the doctor check `login_cli`): while it is missing it announces `login.cli_missing` instead of
`subscriptions` and `subscriptions.parallel`, the hub serves no subscription purpose from it (03-api.md §4.1; so it
also takes no `mailbox.check {subscription_id}`, which clients send by `subscription_parallel`), and the
agent tool answers `no_device` with `login_cli_missing` when no other device can take the login (2026-12-07: a device
without Claude Code took every login and failed each with `login_cli_failed`).
The login of Codex has the same cause: a device that announces `login.program_options` without `login.program` lacks its login program (§10.2b), and one that announces neither needs a newer release.

**Screen, not raw text (ADR-051, KOR-21).**
`claude setup-token` draws a terminal UI: it places words with cursor
positioning instead of spaces, erases lines and overwrites single cells.
The runner therefore replays the PTY output
on a terminal screen of the PTY's window size (`login/screen.py`: printable and wide characters, wrap at the right
margin, CR, LF with scrolling, BS, HT, ESC 7/8, CSI `A B C D E F G H f d J K`; every other sequence without effect)
and reads only its rows.
The labels of the program are constants in one place (`login/setup_token.py`), checked against the
golden's Claude Code pin; a pin change re-checks them (`runbooks/claude-code-upgrade-gate.md`).

- **Wait for the input field.**
  The program shows "Paste code here if prompted" a few seconds after the URL and drops
  what is typed before.
  Step 4 types the code only once that label is on the screen (and 0.3 s later, the program may
  enable its input just after drawing it); not within `prompt_wait` (30 s, counted from the code) → `timeout`, the
  program ended or showed an error before → `login_cli_failed`.
- **Errors while the program runs.**
  A wrong code leaves the program open ("✘ OAuth error: … Press Enter to retry").
  As soon as "OAuth error" is on the screen the login ends with `code_invalid`; otherwise the program must end within
  `token_wait` (60 s; on success it ends by itself 500 ms after showing the token) → else `timeout`.
  An exit status
  ≠ 0 is `code_invalid` with the error on the screen, otherwise `login_cli_failed`.
- **Token.**
  From the screen after the program ended: the rows after the row with "OAuth token", from the first
  non-empty row to the next empty row, stripped and joined (a narrow window wraps the token), must be a whole token
  (`sk-ant-oatNN-…`).
  Without that row (a later version may word it differently): exactly one run of non-empty rows
  on the whole screen that is, joined, a token and nothing else.
  In both ways that run must be the only run of rows
  that looks like a token or a piece of one (token characters only, with the prefix or ≥ 16 long; a token split by an
  empty row leaves a piece on its own run).
  Anything else →
  `token_invalid`.
- **Diagnosis without secrets.**
  A failure after the start logs only the form of the screen
  (`runner.login screen rows=<n> marker=yes|no token_blocks=<n> prompt=yes|no error=yes|no`), never its text, the URL,
  the code or the token.

### 11.3 `claude.login` – mailbox automation (`LOGIN_AUTOMATION=on`; default on platform devices, off on org devices)

KOR-73, ADR-100.
It serves `program.login` as well (§10.2b, ADR-1882 as amended on 2026-12-27); "Second program" below names what its pages need besides.
Same PTY start; instead of step 3 the runner drives the provider's pages itself:

- **Mailbox:** the `mailbox` the request brings for its subscription (only with `subscription_id`, sealed to the device; stored with the login), else the own `mailbox` of the subscription's record (the primary one's too, also for a login without `subscription_id`), else the owner's single
  `mailbox` credential (`credential_missing` without any).
  Address: the request's `email`, else the record's,
  else the mailbox's own.
  A login keeps the record's `mailbox` (with name, note and use).
- **Sandbox** (`LOGIN_SANDBOX`): every login its own browser – a login VM (`WorkVms.obtain_login`, scope `login`:
  warm pool and capacity queue, no organization or owner limit, not billed, deleted with the login `login_ended`)
  driven through `workvm-browser call`, or with `process` a headless Chromium process with its own profile below the
  login's working directory.
  Without a sandbox: `no_sandbox`.
- **Pages** are recognised by structure and address (`login/pages.py`, never the double's markers): `challenge`,
  `email`, `check_email` (link or code from the mail), `register`, `authorize`, `code`; each is handled once, then the
  runner waits `page_timeout` for another page (`unknown_page` otherwise).
  Once the address was sent, a check widget
  left in the page that is invisible or solved by its own answer blocks nothing: the page is `check_email`; a
  challenge title, stage or heading and any visible unsolved widget stay `challenge`.
- **Mail:** INBOX only (never the spam folder); a mail counts only when its single `From` header holds one `@` and
  one address (never the display name), written in the header as it is, at exactly the provider's sender domain
  (`mail.anthropic.com`), and the mail server received it
  after the address was sent (its `INTERNALDATE`, never the `Date` header; at most `DATE_SLACK_SECONDS` = 5 s earlier
  counts as after, the tolerance for the mail server's clock against the device's, as the legacy poll allows); logins
  that share a mailbox take turns until `mail_turn_hold` (11 s: twice that tolerance and 1 s for the whole seconds)
  after the mail read (ADR-100 §2), so while the two clocks differ by less than 5 s either way the window never
  reaches back to the mail the previous login took; ≤ 1 MiB, newest first, poll 5 s, ≤ 10 min;
  the sign-in link (`https://` only), else – when the page has a code input – the six-digit code of the mail.
- **Account:** the login is stored for the address the automation signed in with; a full login whose program reports
  no address or another address ends `token_invalid` and stores nothing.
  Without `email` in the root it also replaces only a login of the same account (`token_invalid`), and a record whose former account nobody knows is never logged in with the general mailbox (`credential_missing`); a login of either program without `subscription_id` takes the mailbox and the address of the owner's primary record (ADR-1882 as amended on 2026-12-28 and 2026-12-29).
- **Registration:** `account {name, birth_date?, consents?}` of the root (never stored or logged): name and date of
  birth are filled, only boxes whose consent was given are ticked (`account_missing`, `consent_missing` otherwise).
- **Check for humans** (never circumvented): the sandbox's picture, sealed to the requester like a response (`seq` =
  its frame, not final, plaintext `{frame, image}`), goes to the hub's relay (`POST /v1/device/requests/{id}/picture`)
  and then the response `verify {frame}`, which carries no picture (ADR-100 amendment of 2026-12-12: the hub stores no
  pictures; the request service refuses to seal a response body with a picture field) – every 2 s when it changed and
  after each click, at most 80 per login; a follow-up `{click: {x, y}}`
  (fractions of the picture) of the user's own identity is clicked at that viewport point (an agent's click is
  ignored, `click_refused`); when the check is gone: progress `verified`; `{relay: true}`, no click within 180 s or
  the pictures used up: `human_check`.
  Without `extended` in the root the check gives up at once.
  The owner may send
  the address from within the check, so while the mail is still awaited the mailbox's turn and the time of the mail
  start with the check (a check after the mail was read takes no turn).
  The
  runner log names how the check ended with the kind of the page seen last (`verify_passed kind=…`,
  `verify_timeout kind=… why=…`, `verify_relayed`, `verify_frames_used`).
- **VNC** (ADR-106, a root with `vnc: true`): the check first answers `{step:"needs_human", vnc_available}` and, when
  the sandbox has a screen (a login VM, or a login container whose image has the label `agent.login.vnc=x11vnc`), offers it to the owner (`vnc/screens.py`) until the check is gone or given
  up; while a VNC connection is open no picture is sent and the 180 s start again at every look.
- **Second program** (`automation.confirm`): the address its program shows is opened instead of the authorization link.
  Three more pages are recognised: `password` (the button that sends a code by mail instead is pressed, the platform holds no password of an account), `device_code` (the one-time code is typed; the consent page after it is `authorize`) and `device_off` (`device_code_off`: the account does not allow such a login, a setting only its holder or its workspace's administrator changes).
  Its mail counts from exactly `tm.openai.com` or `tm1.openai.com` and gives a code only; no link of it is opened.
  The login is through when the program ends by itself, whatever page is shown.
- Progress `browser_started`, `email_entered`, `magic_link_received`, `mail_code_received`, `registered`,
  `verified`, `authorized`; the last three, `mail_code_received` and the `reason` only for a root with `extended`.
- **Places** (`login/slots.py`, rule E-76): each automatic login holds a browser of its own, so it waits for a place before its program starts.
  Any number may be asked for; the hub decides how many run and in which order the others follow.
  The device reports every automatic sign-in it holds, its own renewals of §11.7 included, and its free memory (`login/memory.py`) with `POST /v1/device/sign-in-places`: at once when one comes or ends, and every 15 s while there are any.
  A list of more than 5,000 goes in several reports one after the other, in the order the contract names, and the hub counts over the whole list.
  The hub admits a login while 1 GiB is free for it and, when others run, 2 GiB beside it; one admitted less than 60 s ago counts with its whole 1 GiB, because the measurement does not show it yet.
  One the device still reports as not running never heard of its admission: it is decided again, with its memory and its full 15 minutes.
  A device that cannot measure its memory runs one at a time.
  A login a person asked for comes before a renewal, among equals the older one.
  The wait does not count: the expiry of the request moves while it waits, and its 15 minutes begin with its place.
  The person sees since when the login waits and its place (`waits` of `GET /v1/device-requests/{id}`).
  A login that falls back to the person gives its place back first, and a `manual` one needs none.
- The device decides nothing of it and has no number of its own.
  While the hub cannot be reached the logins wait; a hub that refuses the report ends them with `upstream_error`.
  One plain bound stays on the device: with less than 512 MiB free it starts no login container (`memory_low`), whatever it was told.

Any failure falls back to §11.2 step 3 with `{step:"authorize", url, automation:"failed", reason?}` (the web shows
`login_automation_failed`); follow-ups `{click}`/`{relay}` that arrive while the runner waits for the code are passed
over.
A widget the owner already solved blocks nothing on any page, so one answer of the check is enough: the automation
sends the address itself; the browsers stay undisguised (ADR-100 section 4), and one round of the check reads the page and its picture with one
call (`observe`); a page that cannot be read in a round (it navigates) neither ends the check nor sends a picture,
the next round looks again; a page that stays unreadable for `page_timeout` ends the login as `unknown_page`
(`verify_unknown`), as the automation's wait for a page does.
`mailbox.check {subscription_id}` checks the subscription's own mailbox.
Hermetic tests only (login-CLI double
+ auth-page double + mail double); live tests of logins are forbidden.

### 11.3a `vnc.open` – the screen of a sandbox for its owner (ADR-106)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 and §4 (rule [E-62](../KONZEPT.md#e-62), step P2):
> `vnc.open` of `kind` `login` goes to the central executor, on whose host the login VMs run (one per login, isolated
> from its keys); the login VMs leave the runner devices of the platform with P6.
> Built with step P2 (§10.6b): the hub
> prefers a central executor for the logins and their screen (`subscription_screen`, 03-api.md §4.1), and its
> installation keeps the login VMs.
> On the hub host each login runs in a container of its own (`LOGIN_SANDBOX=container`, built as an opt-in setting by pull request #1860, proposed by pull request #1448 and confirmed by the orchestrator on 2026-12-19 under the owner's standing rule, ADR-538 §2), never in a nested VM.
> Its screen is served by the image's own helper `/opt/login/vnc.sh`, which the executor calls with `docker exec` (`login.container.login_screen`, ADR-106 §2).
> `session` and `mac` stay on the runner device.
> Target of ADR-538 §4a (last steps of P7): the tunnel key of kind
> `session` is sealed to the browser VM guest's boot key and the runner splices ciphertext; kind `mac` stays readable
> by the runner as part of the residual of the dedicated Macs.
> This section describes the state built today.

Root `{kind: "login"|"session"|"mac", id}`, slot `id`, no follow-ups (`vnc/requests.py`).
With the kind `session` it may name the `browser_id` the person saw (the web always does): another open browser of the session is then `failed no_screen`.
The owner and an active agent of the owner get the same answer (ADR-106 §3b; the log line `runner.vnc offered` says `by=person` or `by=agent`); no screen of the owner under the target (a login's offered
check, the open platform browser of a session whose task owner the requester is, or the assigned dedicated Mac of such
a session, 17-dedicated-mac.md §3) is `failed no_screen`.
Otherwise:
`workvm-vnc start` with a one-time password (`failed` with `screen_gone`, `screen_unreachable`, `screen_not_started` or, for any other cause, `upstream_error` when it does not start; starting and stopping one screen never overlap), response
`{step:"vnc", key, password, idle_seconds}`, the device's end of the tunnel (`GET /v1/device/vnc/{request}`, signed
like the device WebSocket), after `{"type":"paired"}` the records joined with `workvm-vnc connect`
(`vnc/tunnel.py`: AES-256-GCM per direction, the record number as nonce).
It ends `ended` (the check passed or was
given up, the login or the browser session ended), `idle` (`idle_seconds` without a record of the viewer; 900 s, the request's whole time, so `timeout`, 5 s before that time ends, comes first, ADR-106 §4c), `closed`,
`unpaired` (120 s), `timeout`, `broken` or `unreachable`; `workvm-vnc stop` on every path; final
`{step:"done", reason}`.
The hub's remote screen channels wait up to 120 s for the other end of the tunnel (`unpaired`) after their accept; the hub times them to the accept, so the wait is no answer time ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
The password and the key are never logged.
A tunnel the hub does not take is tried again twice, signed anew (`vnc/requests.py` `hub_end`), before the end is `unreachable`.
As long as the screen of a session's platform browser is offered or connected, that browser stays open and its session does not act in it ([ADR-106](../adr/106-vnc-when-a-human-is-needed.md) section 4a, 13-work-vm.md §13.2).

### 11.3b `terminal.attach` – the person's terminal on a session's pane (ADR-544, KONZEPT E-56)

Root `{session, window, public_key}`, slot `window` (a reconnect of the same window replaces its former flow), 12 hours
(`requests.service.EXPIRY_BY_KIND`; `terminal/requests.py`); follow-ups `{session, files}` while the connection lasts
(below, files into the window).
Sent by the person or the person's
agent alike (E-49).
The requester must be able to read the session's workgroup in the verified org log before the
device wakes the session or says anything about it (`terminal.readable`; else `failed no_terminal`, as for a session
that is not there).
Every session of a task can be attached, a subagent's as well as the main session (KONZEPT E-56,
change of 2026-12-04).
The session must run on this device with its pane (`agent_starting`, `prompt_delivering`,
`working`, `idle`) in a VM whose golden has the guest change `ADR-544`, for a session of Codex also `SECOND-PROGRAM-TERMINAL` (its own terminal client in the pane, ADR-544 "Both agent programs"; `terminal.requests._has_pane`), else `failed no_terminal`; a suspended session is woken first without a
prompt - a main session by the prompt delivery (`prompts.deliver.Deliverer.wake_session`), a subagent by the subagent
controller with its limits and harness line (`subagents.turns.Turns.wake_child`), both through
`prompts.resume.Resumer.wake` (a wake to be tried again puts the session back to `suspended`, but only when the runner
moved it to `resuming` and no request went to a guest since; one resume of a session runs at a time), its `resuming`
transition with the reason `terminal_wake` (a resume for a monitor run or a platform prompt, also a
notice of the conflict watch or of a merge obligation, a fix order and the continuation after a model error, carries
`platform_wake` and ends the same way, ADR-1495 section 7), kept as the row's
`resume_reason` - and its pane awaited (180 s from the start of the request, the resume and every lookup of the right and
of the pane included, so the answer comes while the window still waits; a pane found only later is not granted; a resume
that takes longer goes on, and the log names its error): once its guest reports the
resumed agent ready (`prompt_delivering`, no transition from `resuming`) the journal makes it `idle`
(`sessions/journal.py`), also when the window closed meanwhile; else `failed no_terminal`.
The VM's host key (`agent-guest-attach.sh hostkey` over `limactl shell`; `failed
upstream_error` when it cannot be read) is read first; then the device
joins `GET /v1/device/terminal/{request}`, sends the host key and a fresh tunnel key as `{step:"terminal", key, host_key}`
and waits up to 120 s for the hub's `{"type":"paired","session","access"}`
(`unpaired`; another session or no access: `refused`; a closed socket: `closed`).
For a main session, also the main orchestrator's (§17.6), the device counts the terminal in its store before the join, and names session and number in the header `Agent-Terminal-Attach` of the join, so the hub holds the task open before it pairs anybody (ADR-4681 section 8).
It sends the keys only once the hub holds the task: the hub's answer to the join names the number (`Agent-Terminal-Held`).
Without that header, or with another number, the hub is of an older release: the answer is `failed flow_unavailable` and no key is sent, whatever `contexts.api` the hub named.
When the join fails, it is `failed upstream_unreachable`.
The window names the reason and asks again; the release brings the hub before the runners, so an older hub beside this runner is short-lived.
The hub's terminal channels wait up to 120 s for their other end after their accept; the hub times them to the accept, so the wait is no answer time ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
Only then it runs
`agent-guest-attach.sh sshd SESSION ACCESS KEY` in the VM - one `sshd -i` for this connection (its privilege separation
directory `/run/sshd` made when missing), the forced command `tmux attach` to the session's pane, read-only for `read`
(`agent_guest.attach`) - and joins its standard input and output with the tunnel (`vnc/tunnel.py`).
It ends `closed`
(the person detached or left, the pane ended, the tunnel went), `timeout`, `broken` or `unreachable`; the `sshd` ends
with its input (killed after 5 s otherwise); final `{step:"done", reason}`.
While a connection is joined the session is
not suspended for idleness (`terminal.attached`) - a main session by the prompt delivery, a subagent by the subagent
controller (`subagents.controller.Subagents.on_pane_at`; the end of its turn is still handled and pinged to its parent
at once), and neither is ended by a VM move (`subagents.turns.Turns.rests`) -, and its idle time counts from when the
last terminal left, also for a connection that began and ended between two rounds of the idle suspension
(`attached.touched`, each of the two with its own view).
Nothing of the stream is logged, only `runner.terminal
attached|closed|failed` lines (and, for files into the window, the lines below).
A turn of text typed into a session's
pane (an accepted prompt the runner never delivered - for a subagent no instruction of its parent) is reported
`working` with the reason `typed_prompt`
(`sessions/journal.py`), which the hub does not count as a delivered prompt.
Such a turn acts as the agent of the task
like every turn (KONZEPT E-72, ADR-636); its acting user, for the audit only, is the one person attached to write
(`terminal.attached.writer`: a connection paired with `write`, its verified requester; none when no or several writers
are attached).

Files into the window (ADR-544 section "Files into the window"; feature `terminal.files`; target of ADR-538 §4a,
step P7: the files are fetched, opened and sealed to the session's guest like the attachments of a prompt, note in
§6.2, and the runner carries ciphertext): while the connection is
joined, a follow-up `{session, files}` of the same owner names 1 to 10 prompt attachments of the session's workgroup
(ADR-109 references) that the person dragged or pasted into the window.
For a connection with `write` access the
deliverer fetches, checks and opens them like the files of a prompt and imports them into
`attachments/window-<follow-up id>/` of the workspace (`prompts.deliver.Deliverer.place_files`, the guest's
`files/import`); the answer `{step:"files", paths}` names their paths in the session's sandbox
(`/srv/sessions/<session>/work/...`, the session's own directory, which its unit binds also when it is shown another name, §4.3; the stage of a later restore replaces it in the transcript).
A reader's follow-up is `failed forbidden`, a malformed one, a file that does
not verify or one the guest's import refuses `failed upstream_error`, a hub, VM or guest that cannot be reached
`failed upstream_unreachable`, any other error of the device (its database, a key that does not open) `failed
upstream_error`; one follow-up's failure never ends the connection or the next follow-ups.
No answer
to a follow-up is final (a final one ends the whole chain at the hub, and the connection with it).
Logged:
`runner.terminal files_placed count=…`, `files_refused code=…`, `files_failed error=<type>` or
`files_unanswered code=…|error=<type>` (the hub no longer takes the answer, or it could not be sent), never a name,
path or content.

### 11.4 GitHub connect (ADR-015)

Which device flow (KOR-65, ADR-077): `{}` runs the OAuth App's (`GITHUB_OAUTH_CLIENT_ID`, form field `scope=repo workflow`)
when it is set up, else the GitHub App's (`GITHUB_CLIENT_ID`); `{app:"oauth_app"|"github_app"}` names one; one that is
not set up ends `{step:"failed", code:"flow_unavailable"}`.
Both tokens are remembered as minted and revoked on
disconnect (KOR-40).
The live channel's `Agent-Features` header names `github.ways` and, when set up,
`github.device_flow` (a client ID) and `github.operator` (the operator's token file), which the hub lists in
`GET /v1/me/devices` for the web.

`github.connect` request → `POST <GITHUB_WEB_URL>/login/device/code` (`client_id`; a network error or `5xx` is
tried again after 2 s and 8 s, three attempts, then `upstream_unreachable`: the request has no effect for the user, an
unused device code expires; KOR-16) → response 1
`{step:"device_code", user_code, verification_uri, expires_in}` → poll `/login/oauth/access_token` with the
interval (respect `slow_down`) → `GET <GITHUB_API_URL>/user` → credential `github {token, login, user_id, scopes}`
(stored with repetition: a read or write lost in transport, `hub_unreachable`, is sent again after 1 s, 2 s and 4 s
like a response, the write with the same record bytes, which the hub answers with the stored version, so a lost
answer never stores a second version; the user has already confirmed the code, so one lost request must not discard
the connection; refusals and answers that do not verify end the flow; a failure is logged with `step=store`; KOR-18;
the same applies to the `claude_subscription` credential of §11.2)
→ response 2 `{step:"done", login}`.
The App is configured with non-expiring user tokens; disconnect = credential
deletion (`DELETE /v1/me/credentials/github`), runners purge caches; the UI links to the GitHub App settings for
revocation at GitHub.

**Operator's GitHub account (KOR-27, ADR-053).**
The operator's own GitHub connection, for exactly one user: the
operator.
`OPERATOR_GITHUB_USERS` names one user; more than one is `config_invalid`
`OPERATOR_GITHUB_USERS:one_user_only` (the daemon does not start, doctor names it; HOT-14).
For that user (the user
of the verified request header) the runner skips the device flow: it reads `OPERATOR_GITHUB_TOKEN_FILE` anew (regular file,
not a symlink, owned by the runner's account, 0600 or stricter, one line with the token, in a directory of the
runner's account that nobody else may write; anything else is not read,
`credential_missing`, the reason logged once), checks the token with `GET <GITHUB_API_URL>/user` (scopes from
`X-OAuth-Scopes` as far as GitHub names them), stores the credential as above and sends the only response
`{step:"done", login}` (final).
A refused token ends `{step:"failed", code:"upstream_error"}`.
Log lines carry
`source=operator`; doctor `operator_github` and the counters `agent_runner_operator_github_connects_total` /
`_connect_failures_total` (08 §3) watch the file and the connects.
Every other user keeps the device flow.
The stored credential is
sealed under the user's `CK` like every `github` credential, so that user can open it, and operations use it only
for that user's own tasks in the workgroups the user released it to (§12 step 3, ADR-053, ADR-636).

**Existing token (KOR-25, ADR-065).**
A second, equal way: `github.connect` with `{token}` (an existing
GitHub token, e.g. that of a GitHub CLI login or a personal access token, HPKE-encrypted to the device like every
request).
No `GITHUB_CLIENT_ID` is needed.
The device checks it with `GET <GITHUB_API_URL>/user`: login and account
ID from the body, scopes from `X-OAuth-Scopes` (a missing header means a fine-grained token: `scopes: []`); a classic
token with neither `repo` nor `public_repo` → `failed scope_missing`; `401` → `failed token_refused`; network errors
→ `upstream_unreachable` (retried as above); an organisation that requires SSO authorisation → `sso_required`.
On
success the device stores the credential `github {token, login, user_id, scopes, source:"token"}` (the device flow
stores `source:"device_flow"`; records without `source` stay valid) with the repetition above and answers
`{step:"done", login, scopes, source}`.
The token is never logged or sent back.
Such a token reaches as far as the
account; the boundary stays the workgroup's allow-list, checked formally and audited for every operation.

**Several accounts, company accounts, signing keys (KOR-47, ADR-078).**
`github.connect` may name the record to fill
(`identity_id`: reconnect a listed account of the requesting user); without it the device updates the primary record
when it holds the same GitHub account (`user_id`), creates the primary record when there is none and otherwise adds a
record (`PUT /v1/device/github-identities/{id}`).
The primary record it read when it decided this is the only one it replaces: when another connection stored another record there meanwhile, the first write is refused already (`upstream_error`) and that record stays (`credentials.cache.ReadFirst`).
Without `identity_id` the device reads the account again before every write as well: another account stored meanwhile under the same record ID is refused in the same way and stays, while a changed release of the same account is kept (`connect_store._Chosen`).
`release_wg` (ADR-636: a connection made in the waiting card of a
task or with `agent-platform github connect --release-wg`) adds that workgroup to the stored record's release `use.wgs`, next to the release a
reconnect of the same account carries over (`connect_store._release`, at most 50 workgroups).
A reconnect over a version this device refuses, for example one older than the version it holds, carries over neither the release nor the signing key: the owner may have withdrawn that release since (`cache.replaceable`, the same read as a login of a subscription).
From then on the device uses the new connection, also when it held a version far above the refused one (`cache._written`).
With `org_id` (only accepted by the hub from an admin of that
organization; the device checks the admin role in the verified log again) only the operator's organization is
served (`OPERATOR_GITHUB_ORG`, below): for any other organization the device ends the request
`{step:"failed", code:"flow_unavailable"}` right after these checks, before any call to GitHub – no device code, no
token checked, no signing key, nothing remembered for revocation (ADR-681) – and the agent tool reports that as
`github_app_refused`, reason `token_company`.
For the operator's organization the device stores nothing: the final
answer `{step:"done", …, body}` – end-to-end encrypted to the requesting admin – carries the credential body.
The
agent tool stores only a body with `source:"operator"` (the operator's account of ADR-078 section 7, below), sealed
under the org key and signed; it refuses any other token an older device still answers (`github_app_refused`, reason
`token_company`, nothing stored), and the browser stores none.
The company account of a team organization is its
GitHub App (ADR-681, `agent-platform github connect --app-id`); a person's token stored as a company record does not
act (`github.identity.valid_body`).
On a platform device with
`OPERATOR_GITHUB_ORG` (requires `OPERATOR_GITHUB_TOKEN_FILE`; platform devices only, `config_invalid` otherwise) an
admin's `github.connect` for that organization takes the operator's token (`source:"operator"`) instead of the device
flow; copies for the users of `OPERATOR_GITHUB_USERS` are stored with `source:"operator"` too, and every change of that
list is audited once (`runner.operator_github_users {count, added, removed}`).
`signing_key:true` creates an Ed25519
key after the account is checked, registers it with `POST /user/ssh_signing_keys` and puts it into the body
(`signing:"registered"`); GitHub's `403`/`404` (scope `write:ssh_signing_key` missing) is `signing:"scope_missing"`,
another refusal `signing:"refused"`; the connection is stored either way.

### 11.5 Pull-request state (removed), branch keeper (removed), conflict watch, auto-merge and auto-fix

No device reads the state of a pull request: the device request `github.pull_status` (ADR-084 §2, KOR-48) is removed.
The hub keeps the state of the pull requests of the core repositories itself (ADR-1137), and the agent tool and the web client read it there (ADR-1316 work package P2; 11-agent-access.md §8.4, 06-web.md §5.6).

The branch keeper (`github.keeper`, `keeper_migrations`, ADR-386 §3, HOT-43) left the runner with ADR-1316 work package P9a (pull request #1965): the device merges no base into a branch, renames no migration and writes no branch keeper notice; the hub detects a conflict and orders its fix (ADR-1088, decision D-4: the session makes every commit itself).
The daemon task `github_branch_keeper` is replaced by `github_pr_watch`, which runs the conflict watch every `events.TICK_S` (120 s); the moved-target check that ran after it left the runner with ADR-1316 P9b (the hub decides, `agent_hub.movedtarget`).
The text of `github.merge`'s migration refusal (ADR-855), formerly the keeper's note, is `github.migration_note.merge_refusal`; it reads nothing.
The keeper's migration notice to an idle or suspended session (the base took its migration number, or its migrations must be renumbered) has no counterpart yet: no hub code tells it, and a session learns of such a finding only from the status `agent/migrations` and the refusal of `github.merge` (open, ADR-1316 status of P9a).
An older runner keeps its keeper; its rows in `runner.branch_keeper` of another outcome than `conflict` are replaced by a newer runner's conflict on the same tip.

**The central conflict watch** (`github.watch`, ADR-608) runs first in each tick.
`GET /v1/device/pr-watch` names every link of an open task whose newest main session is on this device, whatever opened or linked the pull request and in whatever state that session is; the device opens each with the workgroup key.
A link the hub's reader does not cover is read at GitHub: the pull request's merge state (GitHub's `mergeable`) and, for a conflict, its base tip.
GitHub's `mergeable` false only starts the check: GitHub keeps `mergeable` of an older base tip until it recomputed, so a new conflict counts once GitHub reported it in two rounds in a row on the same base tip and head (`watch._confirmed`); until then, and for `mergeable` null with the `mergeable_state` `dirty` of an earlier computation, the link is `checking` and nothing is told (c92f3ca0).
The device merges nothing to confirm or describe a conflict.
A pull request a task opened from its identity's fork and moved into the repository before (a succeeded `github.create_branch` of the task in the repository at the pull request's head commit, `watch.moved`) is `checking` and told no more.
A new conflict - a base tip without a row, a row of another outcome, or a conflict that comes back after the pull request was read `clean` - gets a `conflict` row in `runner.branch_keeper` without a file list; a new head on a tip whose conflict row stands is the same conflict and is not told again.
The notice (`watch._notice`, sender line `PLATFORM_BRANCH`) names the pull request, its branch, the base and the base tip, and asks for a signed merge commit into the pull request's branch (also the branch in a fork) with `github.merge_base`, which names the conflicting files;
it names no files, no fork and no migration note, and depends only on what its prompt ID binds, so one prompt ID carries one text.
Every live session is told by the watch itself: an idle or suspended one at once (resumed), a session in a turn (`working`, `agent_starting`, `prompt_delivering`) through its guest, which holds the notice until the turn ends and tells the agent at its next tool answer (#498);
for a `failed` or `stopped` session the notice is sealed (04-crypto.md §4.11b) with the person of its last turn and sent to the hub, which starts a new main session of the open task where ADR-608 §3 allows it.
The states go back with `POST /v1/device/pr-watch`; notices the hub relays for a live session of this device are handed over the same way, under the row's prompt ID with the row's text.
**The state from the hub's reader** (ADR-1316 P3, 2026-12-21): a link of the core organization of a repository the assignment's `core_repos` lists is covered by the hub's reader of ADR-1137.
Its report names the pull request in the clear (`pull {repo, number}`);
once the hub's own records tie that pull request to the link's task (`hub.core_pull_task`), its item carries the hub's state of the link (`pull`) - `merged`, `closed`, `checking` while GitHub's merge state is not computed for the current head and base, else `conflict` or `clean` for exactly that head and base tip, derived by the hub from its reader's row -,
which the watch reports as it is, with no read of the pull request for its state, no base tip read and no batch query for its state.
A `conflict` of such a link needs no confirmation and no read at all: it is told on exactly the head and base tip the hub names (ADR-1316 P9a).
The device reads GitHub with the task's identity only while the hub's `text_due` holds (its head, base, base tip or GitHub's `updated_at` moved since the mark of the last judgement): the pull request for its title and text, the base tip, the rule on a new tip and the changed files when the text changed;
that judgement goes back with the hub's `text_mark`, and a failure of that read changes no state.
Where the item names the hub's own judgement that the title and text keep the rule (`text_kept`, #3054), the watch reports no code under the hub's mark and reads nothing at GitHub (`watch._hub_kept`).
Once the identity is picked and its client exists, that read is named to the round's GraphQL query of that client's key alone (`BackgroundPulls`, ADR-809 §3; `pullbatch.want`), and a link whose identity is ruled out names nothing.
The pull request is taken from that query only when the query holds it, the answer holds the title, the text and the changed file count, and its author is a user or a bot (`pullbatch.pull` with `text`), else read with REST as before; the base tip comes from the query where it names the base branch.
While GitHub computes the merge state the query's count of changed files is unknown: a text judged before needs none, and a new one takes the count the item names for exactly that head (`changed_files`, #3054), else reads it from the query asked again, then with one REST read (`pulls.read_counted`, ADR-2032 S11).
A covered link whose item carries no `pull` is `checking` and read nowhere (ADR-1316 section 5, no device fallback), also one whose named pull request the hub's records do not tie to the link's task (the hub names `untied` past the bound; an `unbound` of an older hub is ignored).
A link the reader does not cover (another organization, a repository it does not read, an older hub without `core_repos`) is read as above.
A conflict the hub reports as told (`told_key`) is not told again.
A pull request a task ran `github.merge_base` on (any of its sessions on this device; the device reads its own operation journal) without a link of its own is watched for its live newest main session only and told by the watch in every live state.
The links' rounds run at most eight at a time (`watch.PARALLEL`).
A session in a turn that holds or took a notice of the pull request's conflict for an older base tip and the same head gets no second one until it is idle (a notice handed before the pull request was last read `clean` does not count: that conflict was fixed and came back).
The watch reads GitHub for the task owner while the owner still writes in the workgroup (`acting.writing_owner`, ADR-636; `owner_gone`/`no_owner` otherwise), whoever started the last turn.
A notice counts as told once the session's agent took it (its platform prompt accepted), and a session that ends before leaves the conflict untold, so it is sealed for the hub; a notice is attributed in the audit to the person of the last turn, else to the person sealed into a notice the hub relays for the link (ADR-636: attribution only).
A link the device could not read or open is reported `checking`, so it goes behind the others in the hub's order.
ADR-608 amendment of 2026-12-12: an assignment item with `tell` true was the hub's order to tell an idle or suspended session by the watch itself instead of the keeper; a runner without the keeper (ADR-1316 P9a) tells every live session itself and reads no `tell`.
Every report of `checking`, and of a conflict not told, carries `reason`: what happened this round - `unopened` (no record of the session, a link or epoch it cannot open), `owner_gone`/`no_owner`, `identity`, `not_connected`, `repo_not_allowed`, `quota`, `pending` (GitHub has not settled it, or a new conflict waits for its second report), `github`, `failed`;
for a conflict `waiting` (a person's prompt, a pause or the session's lock comes first), `handed` (not taken yet), `in_turn` (the same conflict on the same head in a turn); `keeper` (left to the keeper's round) comes only from an older runner.
An item
may name a closed task's link for the open task that works on it: it is opened with the sealed body and origin the
item carries, like any link.

**Auto-merge on the watch** (`github.automerge`, ADR-695 §10, `contracts/changes/ADR-695.md`): the hub decides auto-merge
and only its merge executor merges (ADR-1660); the watching device merges nothing (WP-29a, RG-04, ADR-1932) and carries
out only the answer's `ready` and `dispatch` (ADR-820).
An assignment item with `auto_merge` is a link the hub made a
candidate, or one whose outcome the hub has not taken yet (also of an ended pull request, a closed task, a link a
person's setting restarted, a link nothing wants any more, with the workgroup switch off or without a valid merge
account, ADR-695 §10 point 2): a hub of WP-29a always sends `attempt` null, and for an attempt a hub before it ordered
the attempt's ID in `pending_attempt` (and `identity_id` null while the workgroup holds it): the device carries nothing
out and reads nothing, reports the outcome it stored for that ID, and writes an ID it has no row for as `outdated` (it
never began it) and reports that; an item without it is read and reported exactly as before.
A link whose attempt the hub's merge executor carries out (ADR-1660 section 3) comes with `attempt` null and no
`pending_attempt`: the device carries nothing out and reports no outcome for it; the hub takes the executor's.
A link the device
cannot open (no record of its session, no key of its epoch) is reported `checking`; with an `auto_merge` in its form it
carries nothing out and reads nothing, and the attempt it names (`attempt` or `pending_attempt`) is reported like a
pending one, with facts null (`unopened_item`).
A row without an outcome (a device before WP-29a stopped during its merge call) is
settled from the pull request with the merge account (`outcome_of`, `merged` only at exactly the head the row
recorded, else `outdated` with `upstream_error`): while `identity_id` is null, or while the device cannot open the
link, it is not reported.
After each round the device names its
unreported attempt rows (the oldest 100) to the hub (`POST /v1/device/auto-merge-attempts`) and marks reported, also
without an outcome, exactly those the hub answers it no longer awaits (`settled`: no link is `merging` with them any
more); a refusal (an older hub without the route) or an unreachable hub changes nothing.
The wipe of a closed task
waits while one of its attempt rows is not reported, unless the device recorded the task `gone` (§6.8, gate
`auto_merge`).
Its report item carries `auto_merge {attempt}`: the device reads no facts (ADR-1316 P5).
The hub builds the facts of a candidate's head itself (`agent_hub.automerge.hubfacts`, with its reader's read-only App,
kept in `hub.core_pull_facts`) and decides on them only while they are fresh (03-api.md, `POST /v1/device/pr-watch`).
The round's reads of a link (an outcome settled from the pull request, the dispatch, the Ready marking) are the type of work `auto_merge` (`automerge.KIND`, set by `watch._auto_merge`), one of `quota.BACKGROUND_KINDS`: background work, held below the background floor and counted as its own consumer.
There is no type of work of an attempt any more (`auto_merge_attempt` and `automerge.ATTEMPT_KIND` are removed with
`carry_out`, WP-29a); `quota.UNFRESH_KINDS` holds only `github.merge`.
An `auto_merge` that misses a field or names no merge account (ADR-820 §4) is no order; the oldest outcome the hub has
not taken is reported also then.
An `attempt` an older hub still orders in the assignment or in the answer of a report (`{id, head_key, facts_key,
merge_method, head_sha}`) is never carried out: the device records it `outdated` when it has no row for it
(`unbegun`), with no GitHub read or write, and reports it; an assignment without an order in its form records nothing.
The outcome goes with the link's next report until the hub's answer names the item, or until the hub answers that it no
longer awaits the attempt.
An `attempt` the assignment or the answer of a report orders (`{id, head_key, facts_key, merge_method, head_sha}`, and
`change_class` for a classed link) is carried out once per ID (`runner.auto_merge_attempt`, written before anything
else with the ordered head, so a restart never repeats it), with the merge account the hub names (`identity_id`, an
organization's company record, ADR-681; no other identity), scoped to the repository, acting for the task owner while
the owner still writes in the workgroup.
The device reads the pull request's base and takes `github.merge`'s lock of the repository and base; under the lock it
reads the pull request again (`still`: open, at exactly `head_sha`, on the locked base, mergeable without a conflict),
then decision D4 (`duties_hold`): the merge account is none of the people of the head - its author, the posters of the
Review 1 and Review 2 comments the guard counts for that head (the merger is no reviewer), an approver of that head,
the authors and committers of its commits; a breach, or one of them GitHub refuses (a `GitHubError` that is not
`retryable`) or that does not read in its form, is `refused` `rights_denied`; a transient failure of GitHub (a
`retryable` `GitHubError`: its rate limit, a `5xx`, a network error) ends the attempt `outdated` without a code, which
the hub does not count against the head.
Then `github.merge`'s own checks (the workgroup's protected branches, merge criteria and separate duties of ADR-094 for
the merge account, agent CI's merge gate, the text rule, the migration check against the current tip of the base) and,
until #1938 (WP-29a), the attempt's own re-check of the A38 review rule and the light checks of the head
(`review_rule.refusal`, `checks_rule.refusal`), which since WP-29c (ADR-1932, amendment of 2026-12-21) are no check of
`github.merge` any more; only then does the device call `PUT …/pulls/{n}/merge` with
`sha` = `head_sha` and the ordered `merge_method`; `405` is `refused` `rights_denied`, `409` `refused`
`merge_outdated`, another failure `refused` `upstream_error` (`github_not_connected` without the merge account); a pull
request that changed is `outdated` and nothing is called.
Since #2106 (2026-12-22) `checks_rule` is no module of the runner: #1938 (WP-29a) removed its last caller.
The
outcome goes with the link's next report until the hub's answer names the item, or until the hub answers that it no
longer awaits the attempt; an attempt the daemon stopped in during the merge call is settled by the pull request
(`merged` when GitHub reports it merged, else `outdated`).

**Auto-fix: the hub's orders "fix merge conflicts"** (`github.autofix`, ADR-1088 section 6): the hub decides from its
central pull request state; the device reads nothing of GitHub for it and only hands over (ADR-820).
The daemon task `github_fix_orders` fetches `GET /v1/device/fix-orders` with every hint `fix_order_now {}` and, for a
lost hint, with the conflict watch's tick (`events.TICK_S`).
The answer is `{orders: [{id, task_id, session_id, priority, prompt_id, text, chat, rehand_after_s, hold_s}]}`: `text`
the instruction the hub built (v3 with its reason line), handed unchanged; `prompt_id` the hub's prompt ID of the order
for that session; `chat` `{repo, number, head_sha, base_ref, base_sha}` for the chat event; `rehand_after_s` and
`hold_s` whole seconds (1 to 86400) the hub sets.
An order that is malformed, has another priority than 1, or names a session this device does not run as the task's
main session hands nothing; a hub without the route (an older one, or the feature `auto_fix_conflicts` off) is logged
once.
A `working` session or one in a start state after the agent came up, and an `idle` or `suspended` one (resumed), get the
text at once with `first` (guest change `ADR-1088-first`): the guest queues it behind the prompt in delivery and ahead
of every other waiting one; the device waits for the deliverer's lock instead of yielding to a person's waiting prompt.
Its row in `runner.platform_prompt` carries the cause `fix_order`, no person, `priority` 1, `handed_at` and
`hold_until`, now plus the order's `hold_s` (runner migration `20261214083159_conflict_fix_priority`): while it is not
accepted and its hold has not ended, the deliverer hands no person's prompt that was not handed yet to the session.
An order handed to an `idle` or `suspended` session that is still not accepted `rehand_after_s` after its `handed_at`
(the guest withdrew it) is handed again under the same prompt ID; a working session's guest keeps it.
A credit or model pause holds the hand-over like a person's prompt, and the start states before the agent came up wait.
With the first hand-over that reaches the guest the device writes the sealed task event `pr.fix_instruction`
`{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version, priority, session_id}` from the order.
Each outcome goes once to `POST /v1/device/fix-orders/{id}` as `{outcome, session_id, code}`: `handed`, `taken` (its
platform prompt was accepted), `lost` (the session is `stopping`, `stopped` or `failed` and its agent did not take it,
also when it was never handed: the hub wakes the task) or `refused` with the guest's code - `guest_unsupported` for an
older guest that refuses `first` (the order is never handed without its priority, and its row holds no person's
prompt), `prompt_id_reused` when another session of the device holds the prompt ID; a refused order is not handed again
while the hub lists it.
While the feature is on, every item of the conflict watch's assignment carries `auto_fix {open, fixing}` for the link's
watching task, not for the link: `open` whether the task has such an order open or running, `fixing` the pull requests
(`<owner>/<name>#<number>`, possibly none) those orders fix.
The hub cannot read a sealed link, so the watch matches itself: it holds back only a link whose own pull request,
opened on the device, is in `fixing` (the repository compared without case; an entry of another form names none).
That link's conflict is read and reported with the reason `handed`, and neither the watch nor a relayed notice hands
a conflict notice of it, so a conflict gets one prompt; every other conflicting
pull request of the task is told as before.

**The hub's notices to sessions** (`agent_runner.notices`, ADR-1316 P4, rule E-88): the hub writes the text of every
notice it sends to a session and decides who gets it; the device writes no text and judges nothing.
The daemon task `notices` fetches `GET /v1/device/notices` with every hint `notice_now {}` and, for a lost hint, with
the conflict watch's tick (`events.TICK_S`).
The answer is `{notices: [{id, kind, session_id, prompt_id, text, line, covers}]}`, only of sessions this device runs:
`text` the hub's prompt, handed unchanged; `line` the hub's sender line, shown after the platform's mark; `prompt_id`
the same for every hand-over of the notice to its session; `covers` the stored notices the one prompt carries.
A notice that is malformed, or of a kind the device does not know, hands nothing and is logged with its ID only; a hub
without the route (an older one) is logged once.
The notice goes through the wake of working modes (an instruction of a person goes first, a paused session is resumed),
stored for nobody with the cause of its kind (`monitor` for the notices of monitors to the hosted orchestrator).
Each outcome goes once to `POST /v1/device/notices/{id}` as `{kind, outcome, session_id, covers}`: `delivered`, or
`held` while the session cannot take it now; the hub lists a held notice again, and an outcome the hub could not be told
is reported with the next fetch.
The `delivered` of a job of the coordinator, of an answer to a turn end, of a note and of a notice of an open pull
request is reported so also once the hub no longer lists it, as its session works.
The hub may have taken a notice of an open pull request back meanwhile; its delivery counts all the same.
So its open report also stands in the runner's store (`runner.platform_prompt.notice_unreported`), written before the
registration goes to the guest: once the guest accepted the prompt, every fetch reports it with its own ID and `covers`
until the hub took it or answered `404`, also after a restart of the daemon (`delivery.unreported`).
A notice the hub lists although its session accepted the prompt before (`runner.platform_prompt.accepted_at`) is not
handed again and reported `delivered`: the guest refuses an accepted prompt, so the notice would stay `held` forever.
That report covers only the item that names the prompt, since another one may have arrived after it; the hub lists the
others again.
For a prompt of the coordinator it covers the jobs the runner kept with the prompt (`notice_covers`), for a notice of an
open pull request the order and the marks of the refused rows kept the same way.
Registrations of one prompt may name different jobs or rows, and the answer to each may be lost: the runner keeps what
each one named with its attempt (`notice_attempts`), and the acceptance names the one the guest took, so exactly that
one's are reported, also after a restart of the daemon.
With a guest that names no attempt only what all of them named is reported.
A job of the coordinator that another registered prompt holds waits for the guest's answer to that prompt, at most 15
minutes of the session's rest, added up over its turns (`delivery.pending`).
The task hears `NOTIFY runner_notices` on its own database connection, sent with the stored acceptance or refusal
(`notices.session_state`), and fetches at once after its commit.
It also fetches at the end of such a wait, not only with the next tick (`delivery._pause`), and when the session begins to rest while a job waits.
The journal changes a wait only once its transaction is committed (`sessions.consume.VmJournal.after_commit`), so a page rolled back loses no counted rest.
Each registration of a prompt with jobs carries an attempt, and the refusal of an earlier registration releases none of them (guest change `COORDINATOR-ATTEMPT`, `delivery._keeping`).
After a report of only some items of a listed notice it fetches the others at once, once per report (`delivery._follow`).
A report goes at most once per fetch, and a fetch before the hub's `Retry-After` passed neither sends it nor counts as a try.
Since P4 the notices of monitors to the owner's hosted orchestrator come only this way: the section `monitor` of the
device state no longer lists them, and the reconcile step `monitor` no longer hands them.

### 11.6 `claude.login` of a further subscription – full login (KOR-71, ADR-092 §1)

With `subscription_id` the login runs `SUBSCRIPTION_LOGIN_ARGV` (default `claude auth login --claudeai`) instead of
`LOGIN_ARGV`, with `--email <address>` appended when an address is known (the automatic login's, else the one the
record holds), the primary record's ID included; only a login without `subscription_id` keeps the setup-token relay of §11.2.
Same temporary directory, allow-list
environment, `BROWSER` capture helper (so the device never opens a browser), PTY and cleanup as §11.2, and:

- **Link.**
  The URL handed to `BROWSER` redirects to `http://localhost:<port>/callback` and is not relayed (the helper
  keeps the device from opening a browser and writes the URL to `url.txt`, which the relay does not read, as in §11.2).
  The response `{step:"authorize", url}` carries the link of the code page from the **screen** (`login/full_login.py`,
  `screen_url`): the non-empty rows after "If the browser didn't open, visit:" (empty rows directly under that label are
  skipped) up to the next empty row or the input field "Paste code here if prompted", joined, and only once that input
  field is on the screen below the link; checked like every authorize URL (else `login_cli_failed`).
  The automation of
  §11.3 opens the same link.
- **No keychain.**
  `PATH` begins with a private directory of the login holding `security`, a script that answers
  lookups and deletes with 44 (not found), refuses everything else with 1 and writes nothing.
  The program reaches the keychain only through it; the keychain is never written.
  Measured with 2.1.330 on 2026-11-30 past the code input: a failed lookup stops the program
  ("Couldn't save your login …", exit 1); not found (44) for lookup and delete plus a refused write keeps the
  login in its plaintext store inside the temporary directory.
- **Login.**
  After the code the program must end with status 0 within `token_wait`.
  The runner reads
  `$CLAUDE_CONFIG_DIR/.credentials.json` (`claudeAiOauth`; regular file of the runner account, not a link, ≤ 64 KiB)
  and the address of `.claude.json` (`oauthAccount.emailAddress`, optional).
  Missing or malformed → `token_invalid`;
  `scopes` without `user:profile` and `user:inference` → `scope_missing`; after the automation of §11.3 or §11.7, no
  reported address or one other than the one it signed in with → `token_invalid`.
  The record gets `{token, refresh_token,
  expires_at, scopes, subscription_type?, rate_limit_tier?, email, kind:"oauth_login"}` plus the kept `name`, `note`,
  `use` (no `relogin`).
  The tokens never reach a log, a response or a guest (sessions get `token` only, §10.1).

### 11.7 The platform's own login of a subscription (SUB-NEED, 2026-12-01)

The device that measures the owner logs a subscription in again by itself - without a request and without a
person - when it is not measurable or will not be soon (§10.6a) and the platform can sign in: the record's own mailbox
(KOR-73), else the owner's single mailbox of §11.3 (`login/unattended.py`).
It runs the full login of §11.6 with
`--email` (the record's address, else the mailbox's) and the automation of §11.3 in the login's own sandbox (§11.3,
`LOGIN_SANDBOX`), types the code and writes the login as the record's next version without a request (the measuring
device may write the record, ADR-092 §2; `name`, `note`, `use` and `mailbox` stay, `relogin` goes) - never a login for
which the program reports no address or another address than the one it signed in with (§11.6, `token_invalid`).
A check for humans
is never answered: the login gives up at once (`human_check`) and the owner is asked (§10.6a); the owner's next
`claude.login` (`extended`) starts a new check and shows it - also when the provider's check has run out meanwhile.
Every other failure (`LOGIN_AUTOMATION` off, no sandbox, an unknown page, no mail in time, the program, the write) is
`login_failed`; without a mailbox nothing starts (`mailbox_missing`).
The record's address is the one its token names, else its `email`; a record that holds or held a login and names neither is logged in only with its own mailbox (`mailbox_missing` otherwise), and a login of another account than the record's at the time of the write is not stored (`token_invalid`, ADR-1882 as amended on 2026-12-28).
The write is bound to the record's ID and the version the login began with: a record logged out, deleted or changed meanwhile stays as it is (`store_refused`).
A ChatGPT record is logged in again the same way with its own program and the confirmation of §11.3 (`quota.program_renewal`, ADR-1882 as amended on 2026-12-27).
The primary record of either provider is logged in like a further one; its login is written on `PUT /v1/device/credentials/{owner}/{kind}` with `renewal: true` and the `address`, by which the hub tells it from a renewal, for a Claude record only towards a hub with `subscriptions.primary_renewal` (`quota.subscription`, ADR-1882 as amended on 2026-12-29).
`quota.own_logins` keeps the waits for both, also through a restart of the daemon.
The poller tries again after 6 h (`human_check`)
or 1 h (the others), one login per record at a time, in the background; the logins end with the daemon.
Each of these logins waits for a place like an automatic login of §11.3 (`login/slots.py`); the hub decides which of them run, and a login a person asked for comes first.
Nobody asked for such a login, so its wait stands in the log (`runner.unattended waits_for_a_place place=… id=…`).
A login that succeeded but whose token the usage endpoint refuses counts as `login_failed` of the new version, so repeated refusals never start one login after the other.
Logged:
`runner.unattended started|renewed|failed id=… reason=…` - never a token, code, URL, address or password.

### 11.8 No login is stored without its address (ADR-1892 §6e)

The writers of a login (`credentials/subscriptions.py` `store_login`, `credentials/cache.py` `put`) call `credentials/addresses.py` themselves, so no login of either program can leave its address out.

- **No record before its login.**
  A new record exists only once its login completed: the request brings what it is to hold (`name`, `note`, `mailbox`), and the device stores it with the login in one write.
  A login that fails leaves nothing behind; a record a client from before wrote first and no login filled is reported `login_incomplete` (§10.6a).
- **Which address.**
  For ChatGPT the one its access token names, else the login's own `email`; for Claude the login's own `email`, else the provider's profile asked with the new token.
  It is stored as the record's `email`, never as null.
- **With the record.**
  The same request carries `address`, sealed for the owner under the `CK` epoch of the record, and `addresses`, sealed per organization under the newest `OK` this device holds.
  The organizations are the owning one, those the record's `use` names and those the hub names for the owner (`GET /v1/device/subscription-addresses`).
- **An organization the hub refuses.**
  Only the owning organization's address is required of a login.
  When the hub refuses another one of `addresses`, the login goes once more with the owning one alone, and the measuring round writes the rest (§10.6).
- **No address.**
  Nothing is stored, and the login ends with `token_invalid` when the account names none, `upstream_unreachable` when the provider gave no answer, or `credential_missing` when the device lacks the key of the owning organization.
  The hub's own refusal (`400 request_invalid`, `detail.reason` `address_required`) ends the login the same way: `token_invalid` at `/address`, `credential_missing` at `/addresses`; the log line `store_failed` carries `code=address_required`.
- **Pool secrets.**
  A secret `operator_subscription` with a token names its account in `email`; one without it is not imported (log `pool_import_refused id=… reason=no_address`).
- **Renewals and re-seals** change no account and send neither field.

The device announces the feature `subscriptions.addresses`.
The address, the token and the keys are never logged.

## 12. Operations (ADR-012)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4 (rule [E-62](../KONZEPT.md#e-62), step P4): every
> operation of this section that needs a credential (the GitHub operations, `mail.find` of §12.2, `dfx.debug` of
> §12.3) is executed by the central executor for sessions on platform devices, never with a credential opened on a
> runner device of the platform; the runner keeps the operations that act on VMs and carries only ciphertext for the
> workspace transfers of `github.checkout`, `github.bundle` and `github.merge_base` (central executor to the guest's
> boot key) and of `github.commit`, also with `merge: true` (guest to the central executor); the branch keeper, which
> had a merge commit of its own, left the runner with ADR-1316 P9a; a guest without a boot key
> keeps the old path until its VM moves to a golden of P3 or later (ADR-538 §4).
> Devices of an organization are the recorded exception
> of ADR-538 §6 until open decision D-538-1.
> This section describes the state built today.

Pipeline for every `request_operation`:
1. Guest api: tool arguments that break `mcp/tools/request_operation.input.json` or that the runner could not store
   (a NUL character or lone surrogate in a string, nesting deeper than 64 levels) are refused with `params_invalid`
   (journaled `platform.refused`; no `operation_id`, nothing reaches the hub, KOR-09).
   The parameters may come as the
   object `params` or as its JSON text `params_json` (PARAMS-JSON, task #813: a model path that sends an object of
   free keys empty); the guest decodes the text first, with the same strict parser and storable rule as the object
   form, and refuses both forms with content, neither form, and a text that is no such object the same way.
   An
   unknown `type` or `params` that break `ops/<type>.params.json` → still forwarded with `local_check:"rejected"` (so
   it is recorded), then `rejected` returned.
2. Control journals `operation.request`; runner receives it, assigns state `received`.
3. Runner formal checks (`03-api.md` §9) on plaintext (target of ADR-538 §4a, rule E-62, last steps of P7: for the
   sealed parameters of `workvm.*`, `test.run`, `browser.*` and `subagent.*` the session's guest makes these checks
   against the same contracts and hands the runner the outcome): settings from the latest verified `settings.workgroup`
   event (no event: the defaults, no repository list; a stored event that no longer opens: no repository allowed;
   ADR-054), repository list when set, a GitHub identity of the task present, sizes, secret patterns.
   For `github.commit` the runner takes **one** workspace export
   snapshot into the scratch directory `tmp/op-<id>` here, before registration; scan, local tree SHA and the later
   commit all use exactly this snapshot (`03-api.md` §9).
   **The agent of the task (KONZEPT E-72, ADR-636; before: HOT-14, ADR-070).**
   A session's agent acts as the agent of
   its task: an operation that needs a personal connection (today every `github.*` type) opens only the **task
   owner's** records, and the owner's own GitHub connection only while its sealed body releases it to the session's
   workgroup (`use.wgs`); never the connection of the person who started the turn; a choice of another person's own account is refused and
   alerted (`runner.alert github_identity_foreign`, ADR-628).
   A typed turn, a prompt of any
   writer and a continuation of the platform get the same access.
   The runner still keeps the person of every turn for
   the audit: the author of every verified prompt (`prompt_event.author_id`); the guest's `session.state
   prompt_accepted` of a main session sets the turn's acting user (for a turn of typed text the one person attached to
   write, `terminal.attached.writer`), `idle` closes the turn; a second prompt of another (or an unknown) author in the
   same open turn leaves the turn without acting user.
   `operation.request` is stamped with the acting user at receipt
   (`operation.actor_id`, the registration's `triggered_by`); a child session takes the acting user of the
   `subagent.request` that started it.
   One module decides and opens the credential (`credentials/acting.py`); a
   structural test keeps it the only one.
   The `operation.result` event names the user whose connection an executed
   operation used (`connection_of`, the task owner).
   Users and their agents author prompts; a prompt
   of an agent counts as its user's (ADR-082).
   Credential kinds of a session (inventory): `github` is the only personal connection an
   operation uses; the model access is the session's, chosen at its start, its consumption carried by the
   organisation (KONZEPT A15); `mailbox` and the login kinds serve only that user's own device requests.
   **Held instead of rejected (KOR-25, ADR-066).**
   If the check of a `github.*` type fails with `github_not_connected` (no
   usable connection of the task owner, on a device that may receive the owner's credential key: `credentials.cache.eligible`,
   or a platform device the verified platform log certifies while the platform key can bring the key, i.e. a certified platform device is a `cred` reader of that user and seals its key, ADR-470, judged again after bringing the logs up to the hub's heads, `github.identity.waiting_helps`; on any other device the connection can never arrive and the check fails at once with `identity_unavailable`, not
   held, naming the cause and the repair, ADR-082 section 9.1), the operation is not rejected but held locally before registration: state stays `received`,
   marked held with the reason and `until` = receipt + 15 min.
   The runner writes one `session.status`
   `{state:"waiting", waiting_for:"github_connection", operation_id, operation_type, repo?, for_user, until}`
   (`03-api.md` §10; `for_user` = the task owner), which the web shows to the owner as a card in the task's chat
   (everybody else, the task owner too, sees whom it waits for).
   It checks again at every
   scan (5 s) and as soon as a new `github` credential arrives; when the check
   passes the operation goes on normally (steps 4–7; the MCP call answered `pending` after 20 s, the result comes with
   the ping `operation.finished`).
   At `until` it is rejected with the original code and the message "…not connected
   within 15 minutes" (audited like every rejection).
   Flood limits: at most 3 held operations per session at a time
   (more are rejected at once as before) and at most one `waiting` event per session and reason per
   60 s. The registration expiry (10 min in `received`) counts for a held operation from the end of the hold, and so
   do the 29 min after which an `accepted` operation is no longer executed (ADR-798 §5).
   A held operation whose session ended meanwhile (`stopping`, `stopped`, `failed`; closing a task stops its sessions)
   is rejected with `not_found` without running its checks.
   **Held for access (KOR-65, ADR-077).**
   A repository-level pre-check that GitHub refuses for access (`404`; `403`
   for an organisation's OAuth App restriction, its ban of classic tokens, or SAML single sign-on) fails with
   `repo_not_accessible` and the one next step (`github.reach`), and is held the same way with the reason
   `github_access`; the `waiting` event carries `next {action, owner, url?}`.
   A repository the identity reads but may
   not push to (`permissions.push` false) is no access refusal and never held (HOT-33, `github.fork`): the write types
   go to the identity's fork (found by its parent, also under another name, or created at execution when the
   repository allows forks; the result names it as `fork`), `github.create_pull_request` comes from that fork, and
   without a usable fork the pre-check fails `repo_read_only` at once with the account, its rights and the next step.
   Before it looks for a fork, the pre-check asks the hub which company account writes the repository itself and acts with that one (`github.branch_home`, `GET /v1/device/core-writer/{owner}/{name}`, HOT-33 addendum of 2026-12-31); the hub names none for a branch that stays in a fork.
   Without a decision of the hub the operation is `upstream_error`, never a write to a fork, and the device reads nothing at GitHub to decide itself.
   The hold is for what a person can change and the runner then sees by itself (a connection, an installation, an
   approval, an authorisation); a missing right to push is not such a state.
   While the task owner's credential is
   unchanged the access is checked again at most every 30 s (an installation, an approval or an authorisation at
   GitHub reaches the runner only through a new check); a new credential is checked at once; a changed reason or step
   is announced again.
   That an access granted at GitHub, with the credential unchanged, ends the hold by such a timed check and not by the event is a defect against [E-105](../KONZEPT.md#e-105).
   At `until` it is rejected with the timeout text followed by the step.
   A credential GitHub refused is remembered by its record
   version (`held_credential`): the pre-check asks GitHub again only when a new version arrives.
   A fourth held
   operation of a session is rejected at once with a fixed text saying that the person is already being asked.
   `github.request_connection` has no other check: its pre-check asks `GET /user` once; held while the task owner is not
   connected (on a device that may receive the connection, `github.identity.waiting_helps`, also a certified platform
   device while the platform key can bring the key, ADR-470; on any other device
   `identity_unavailable` at once) or the token is refused, else answered with `{login}` from the credential.
   The session's context and the harness state the owner's GitHub connection
   (connected as `<login>`, which acts only in the workgroups the owner released it to - KONZEPT E-72 point 1B / not
   connected) and the rule: if the task needs GitHub, request the operation even
   without a connection; the platform obtains the connection from the user; do not explain what is missing and do
   not offer workarounds.
   **GitHub identity (KOR-47, ADR-078 §§2–4).**
   Every `github.*` check first resolves the identity the operation acts
   with (`03-api.md` §9): operation parameter → session → task → workgroup default → organization default → the task
   owner's own primary record (only while released to the workgroup) → the operator's account (`OPERATOR_GITHUB_ORG`),
   among the identities the task owner may use (own records released to the workgroup; company records of the task's
   organization; the operator's account for members of its organization, checked against the verified membership
   log).
   The human is the task owner (ADR-636; an unknown owner: `identity_forbidden`); without any identity while the
   owner's own record is not released the operation is rejected `identity_unavailable` with the remedy
   (`agent-platform credentials release-github`); the owner's own records act only while the owner still writes in
   the workgroup by the verified log, an owner removed or without write access there is rejected
   `identity_unavailable` (`acting.OWNER_LEFT`, not held) before GitHub is asked; a choice of another person's own
   account is `identity_forbidden` and alerted (`runner.alert github_identity_foreign`, ADR-628).
   Choices and defaults come from the
   desired state and are kept in the store (`github_selection`, `github_default`), so a restart without the hub never falls back
   to another account; identity records are fetched by ID (`GET /v1/device/github-identities/{id}`), verified like
   every credential record (a company record only with an active admin of its organization as author) and opened with
   the user's `CK` or the org key of the record's epoch.
   An explicit choice the human may not use is rejected with
   `identity_forbidden`; one whose record is missing or does not open is held like a missing connection.
   The
   executors open exactly the resolved record.
   The runner announces the feature `github.identities` on its live
   channel.
   **Private organization and company accounts (ADR-113).**
   In a private organization (the `private` flag of its
   verified genesis; an organization whose log is not loaded counts as private) only the task owner's own record is
   usable, while released to the workgroup (ADR-636): no company record, no default, no operator's account; without the
   owner's released connection the operation is held for it.
   In a team organization a company record of the task's organization is usable only in the workgroups it is
   enabled for (`github_enablement` of the desired state, kept in the store; while a hub never sent it, every company
   record stays usable); the operator's account stays the last fallback there.
   A `github.commit` whose author or
   committer is a company record has that record as both, is signed with its key (`signing:"none"` is
   `identity_forbidden`, a record without key `identity_unavailable`; a GitHub App record holds no key and GitHub signs
   its commit, below) and names the person of the turn first as `Co-authored-by` with the login of that person's own
   primary identity (a credit, no use of the person's access; for a typed turn or a turn without one known person the
   task owner, ADR-636); a human without one (none, a copy of the
   operator's account, or the committing account itself) gets no trailer and the commit goes on (ADR-113 section 3).
   The
   runner announces the feature `github.enablement`.
   **GitHub App as company account (ADR-681).**
   A company record may hold a GitHub App instead of a token
   (`contracts/credentials/github.json`, App form: `source:"app"`, `login` `<slug>[bot]`, `app {app_id, client_id?,
   slug, private_key, installations}`); a person's record in that form never opens (`credentials.acting`,
   `app_form`).
   The runner mints the tokens itself (`agent_runner.github.app`; the JWT code is shared with the CI
   controller of spec 16): the App JWT (RS256, `iss` the client ID, else the App ID; 60 s back, 9 minutes ahead), the
   installation of the operation's repository from the record's `installations` by owner login, else `GET
   /repos/{r}/installation` with the JWT (kept an hour), and an installation token per (installation, repository,
   permission set) through `POST /app/installations/{id}/access_tokens {repositories: [<name>], permissions}`: the
   permissions of the operation's type (`app.WANTED`, exactly those of the endpoints its path calls, pre-check
   included, as GitHub enforces them on a private repository; `metadata` read always): branch writes `contents`
   write; `github.merge_base` `contents` write and `pull_requests` read (`app.ON_BRANCH`: it reads the pull request
   first, which GitHub refuses to `contents` alone on a private repository); `github.merge` `contents`
   write and `pull_requests` read (`app.ON_BRANCH`) plus what its gates read (`merge.gate_reads`, `app.reading`: `pull_requests` for separate duties, verdicts
   and approvals, `checks` and `statuses` for green checks and agent CI's gate);
   since WP-29c (ADR-1932, amendment of 2026-12-21) the pre-check reads no review comments and no workflow runs - the light-check and review rules of ADR-1153 are the hub's, judged by its merge executor;
   the migration check and the text check read the pull request's files with its `pull_requests` read, for every repository (`merge.MIGRATION_READS`, ADR-855); `github.create_pull_request` and
   `github.update_pull_request` `pull_requests` write, with a `body` also `contents` read (`app.reads_of`), with
   `draft` also `contents` write (`app.writes_of`, `app.DRAFT`: GitHub refuses the draft mutations without it; the
   Ready rule of ADR-1298 reads the pull request, its comments and the trusted file with these and the read token);
   `github.comment` `issues` write and `pull_requests` write (`app.EITHER`: GitHub decides a comment on an issue
   number by `issues` on an issue and by `pull_requests` on a pull request, and refuses `issues` alone there), an A38
   review comment, always on a pull request, `pull_requests` write and `contents` read (`app.ON_PULL`);
   the labels the company App writes for an author on a pull request (`labeller.LABEL_TYPE`, `github.label`)
   `pull_requests` write (`app.ON_PULL`), with the gate's dispatch of a newly added `ci` also `actions` write
   (`app.GATE`);
   `github.create_issue` `issues` write; `github.update_issue` `issues` write and `pull_requests` write (`app.EITHER`:
   it closes or reopens a pull request's number with `state` alone); `github.list_issues` `issues` read;
   `github.get_issue` `issues` read and `pull_requests` read (a pull request's number);
   `github.get_pull_request`/`list_pull_requests`/`list_reviews`/`list_commits` `pull_requests` read (a brief
   `github.get_pull_request`, the default, also `checks` and `statuses` read); `github.get_checks` `checks` and `statuses` read;
   `github.get_job_logs` `actions` read, for a pull request `number` also `pull_requests` read and for a `ref` also
   `contents` read (`app.ACTIONS_HEAD`); `github.rerun` `actions` write and `pull_requests` read (the run, the task's
   pull requests, the re-run); `github.workflow_dispatch` `actions` write, `contents` read and `pull_requests` read
   (the task's pull requests, the workflow file on the head, the comparisons with the default branch, the dispatch;
   ADR-1259); `github.checkout`/`bundle` `contents` read; the background readers (`ops.READ_PULLS`: the outcomes,
   `pull_requests` read - the moved-target check reads nothing of GitHub on the runner since ADR-1316 P9b, the hub
   runs it, `agent_hub.movedtarget`; `ops.READ_CONTENTS`: the conflict watch (`github_pr_watch`) of a linked pull
   request the hub's reader does not cover (ADR-608), `contents` and `pull_requests` read; `ops.READ_REFS`:
   an upstream's tip, `contents` read); any other type and a token without repository (`github.list_repositories`)
   `metadata` read alone; `workflows` write only for a move of a ref that brings a change below `.github/workflows/` or
   whose new tip holds a file there that the default branch does not hold with the same content (GitHub refuses both
   without it, ADR-681) - a push, a new branch and the forced move of a rebase, each decided with
   `push.workflows_between` and opened with `ops.widened_client`, and a commit or a replayed tree of a rebase whose
   tree entries reach there, `app.touches_workflows`, since GitHub refuses such a `POST /git/trees` without it; never
   for any other commit or tree),
   narrowed to what the installation grants.
   These permissions decide what the operation writes; it reads (every
   `GET`, GraphQL query and download of its client) with the read token of the installation and repository
   (ADR-1052 section 1, `app.AppTokens.reader`, type `app.READER_TYPE`): every repository permission an operation
   type reads with (`app.READ_ALL`) at `read`, narrowed to what the installation grants, never a write permission,
   never an organization permission (`organization_*`: `repositories: [<name>]` does not narrow it) and never
   `actions_variables` (`app.OWN_READS`); a scope without repository, or one that asks for a permission outside
   `app.READ_ALL` (`github.approval_gate`), reads with its own token.
   A `403 Resource not accessible by integration` of such a token is a
   missing permission (`reach.permission_refusal`: `upstream_error` naming what the token lacks), never the step to
   install the App - in the repository check, in a later read of a pre-check (`reach.forbidden` in `access.client`
   and the merge's gates) and in an executor alike, never the general "The repository could not be checked at
   GitHub.".
   A read of
   another repository than the operation's, and a background read of several repositories, opens one client per
   repository (`ops.on_repo`).
   Tokens live in the daemon's memory only and are renewed 5 minutes before they expire; a `401`
   drops one; uses of one token key wait for each other while it is minted, uses of other keys never do.
   A retried
   `github.rebase` of an App takes the commits an earlier attempt wrote onto the branch (by parent, tree and message),
   and an App not installed on the upstream reads the upstream's tip with the operation's own token.
   The scope (type and `repo`) comes from the operation each client is opened for (`ops.client_of`,
   `app.scope_of`); every client of the record uses the rate gate `installation:<id>`, the JWT requests `app:<app_id>`.
   A repository the App is not installed on is `repo_not_accessible` with the next step `install_app`
   (`<web>/apps/<slug>/installations/new`): held in a pre-check like every access refusal, the failure's message in an
   executor.
   Only a `404` of `GET /repos/{r}/installation` says so (`app.AppTokens.located`): when GitHub refuses the mint for the repository, or no longer knows the installation the record names, the runner asks there first.
   The one exception is `github.release_review`, which reads nothing at GitHub (`ops.write_client`): a refused mint is its `review_not_connected`.
   It asks there as well when GitHub answers a read of the repository itself or of its list of pull requests (`GET /repos/{r}`, `GET /repos/{r}/pulls`, `client.missing_repo`) `404` although it minted the token for it (`ops.app_client`), and drops both tokens: an installation GitHub still names makes that `404` a failure of the moment.
   Another installation GitHub names is used; an installation it names but mints no token for, and a lookup that fails for the moment, are failures of the moment (`upstream_error`, held as `github_unavailable` in a pre-check).
   **A renamed repository.**
   When GitHub answers a request for a repository with a permanent or method-keeping redirect (`301`, `307` or `308`, `client.MOVED`), the runner takes the name for a former one and does not follow the redirect, since the workgroup's list and the hub's rules go by the name.
   With every kind of connection the operation is refused at once with `repo_not_accessible` and the request to use the current name (`reach.renamed`): without a next step for a person and never held.
   A redirect of a request for one issue, branch or commit (which a branch may name) does not count (`client.moved_repo`): it may concern a transferred issue or a renamed branch alone, so that stays an ordinary failure.
   The account check of ADR-078 section 4 is `GET /app` with the JWT naming the record's `app_id`, once per record
   version.
   An App record counts as a signer (FIX-03): `keyed` lists it, `may_write` is its installation's
   `contents: write`, and the pre-check data's `signing` is `"github"`.
   The runner announces the feature `github.app`.
4. Dedupe tag (`04-crypto.md` §4.10) with the current WK epoch.
5. Encrypted `operation.params` event, its `params` in the stored form without file contents (`operations.contentfree`, 03-api.md §10 "Stored forms", owner decision of 2026-12-12); `POST /v1/device/operations` (with `triggered_by` = the person of the turn, for the audit only, and, for
   `github.*` types, `github_identity` = the resolved identity; KOR-47) (retry with backoff while the hub is
   unreachable; 10 min in `received` → `expired`, `hub_unreachable`).
6. Decision: `accepted` → execute (§12.1) with transitions `executing` → `succeeded|failed` - unless a drain holds it
   (`agent-runner operations drain`, §1.2, ADR-618): the marker is checked in the transaction that would set
   `executing`, under the drain's shared advisory lock, and a held operation stays `accepted` (`drain_held` in the log,
   once) until the drain ends.
   A `test.run` is never held by a drain (`drain.UNHELD`): a restart does not end it.
   An operation found `executing` after a restart ends `timeout`, but one of `drain.RESUMABLE` (`test.run`, `subagent.request`, `subagent.instruct`) is taken up again on the attempt it was in ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)).
   Towards a hub with `limits.api` 25 the step of a `test.run` to `executing` says `test_vm: waiting`, and `test_vm: running` follows when its command starts in a VM of this device, or while the run of another operation it joined runs on any device ([ADR-4759](../adr/4759-a-wait-has-a-state-of-its-own.md), `agent_runner.operations.test_vm`).
   `duplicate` → load
   the original's `operation.result` (if the original is not final yet: wait within the MCP wait time, else return
   `pending` with `duplicate_of`), return with `status:"duplicate"`; `denied`/`rejected` → return.
   The original
   counts only when it is of the same workgroup and carries this operation's dedupe tag (its local row's tag, or the
   `dedupe_tag` of its `operation.result`); any other original the hub names stays `pending` with `duplicate_of`.
7. Result: outbox `event` (`operation.result`, with `dedupe_tag` when the registration had a dedupe slot) then
   `operation_transition`, then `POST /v1/pending/{id}/answer`.
   If the MCP call already returned `pending`, a ping `operation.finished` is sent, which wakes an idle main session
   (§9 "Wake").

### 12.1 Executors (host side, REST and Git's smart HTTP protocol, no `git` binary, scratch under `tmp/op-<id>`)

- **Git data travels over the Git protocol** (ADR-370 addendum of 2026-12-26, #3055): GitHub does not count its requests against the REST quota.
  The reads of a branch's tip, of commits, trees, blobs, archives and comparisons that the steps below name are sent over REST only when the Git protocol does not answer.
  - Reads (`POST <web>/<r>.git/git-upload-pack`, protocol version 2): refs (`gitdata.tip`), the commit graph (`gitdata.merge_base`, `gitdata.contains`), listings of trees (`gitdata.listings`), contents (`objects.fetch`), the files of a commit (`archives.plain`), a single file or directory (`gitfiles.contents` through `absent.contents`), the paths a branch changed (`gitfiles.changed`).
  - Every object is read under the ID its content has, so a wrong one is never taken for the one asked for.
  - Whole commits come from the Git mirror of the local network first where the hub answered the registration a ticket ([ADR-4717](../adr/4717-a-git-mirror-in-the-local-network-serves-reads.md), `github.gitmirror`): `github.checkout`, `github.bundle` and the archives of `github.merge_base`.
    The mirror gets the ticket and never the GitHub token; bounds: 2 s to connect, 15 s to the first byte, 20 s without a byte, 60 s in all.
    Every failure - also a pack that lacks an object or holds a wrong one - leads to the read from GitHub; the result names `source` and `mirror_fallback`.
    A bundle's pack from the mirror is read whole first (`github.gitwhole`), in a process of its own, at most 16 GiB unpacked and 180 s.
    At most two of these checks run at once per runner process; a further bundle is read from GitHub without waiting, with `mirror_fallback` `busy`.
  - Writes (`GET <web>/<r>.git/info/refs?service=git-receive-pack`, `POST <web>/<r>.git/git-receive-pack`): new blobs and trees with one push of a ref `refs/agent/transfer/<UUIDv7>` that is deleted again, also after a failure (`gitsend.held`); the creation and the move of a branch from exactly the commit it was seen at (`gitsend.move`).
    More than 64 MiB of content (`gitsend.CONTENT_LIMIT`) goes over REST, one file after the other.
  - A refused move of a branch that did not move meanwhile is answered with GitHub's refusal, not as `non_fast_forward`: a rule of the branch is the reason then.
  - `POST /repos/{r}/git/commits` stays, one per commit: GitHub signs an App's commit, or takes a person's signature, only there.
  - The token goes as HTTP Basic credential to the configured web host only, without a redirect; it reaches no VM and no log.

- Type: `github.list_repositories`
  - Steps: `GET /user/installations` → `GET /user/installations/{id}/repositories` (paginated); a token without the GitHub App (`403` on `/user/installations`, ADR-053) lists `GET /user/repos` (paginated, same limits) instead - the same for a connection with an existing token (§11.4); mark `allowed` from settings (every entry when the workgroup sets no list, ADR-054);
    a company account's GitHub App (ADR-681) lists `GET /installation/repositories` (paginated) of every installation (the record's `installations` and `GET /app/installations`), each with its own read token, a repository once
- Type: `github.checkout`
  - Steps: resolve ref (`GET /repos/{r}/commits/{ref}`) → `GET /repos/{r}/tarball/{sha}` streamed to scratch → safe extraction (regular files/dirs only; reject absolute, `..`, links, devices; strip the top directory;
    size limits) → re-tar (files `0600`, `0700` for `100755`: the execute bit survives, HOT-62) → `files/import?dir=repos/<owner>/<name>&replace=true` (`<owner>/<name>` in lower case: GitHub names, the allow-list and the dedupe are case-insensitive; the result's `dir` names the path, KOR-10); remember base sha per (session, repo).
    The tree has no `.git` (files `0600`, `0700` for `100755`, HOT-62): for real Git a session uses `github.bundle`
- Type: `github.bundle`
  - Steps: HOT-58.
    Resolve `ref` (default branch when absent) and `base` (`GET /repos/{r}/commits/{ref}`) → one Git fetch over smart HTTP, protocol version 2 (`POST <web>/<r>.git/git-upload-pack`, `command=fetch` with every `want` and `done`, the token as HTTP Basic credential to the configured web host only, no redirect;
    still no `git` binary) streamed to scratch (≤ 512 MiB, `size_exceeded`) → read as untrusted (`gitwire`: pkt-line framing, side bands, `ERR` → `not_found`, pack header and the trailer of the repository's object format, SHA-1 or SHA-256; the objects are not parsed) → v2 bundle (a v3 bundle with `@object-format=sha256` for a SHA-256 repository;
    `refs/heads/head`, `refs/heads/base` when the base differs, `HEAD`) → plain tar with the one file → `files/import?dir=bundles/<owner>/<name>&replace=true`.
    GitHub serves every commit reachable from a ref of `repo`, pull-request heads included, so the head of a pull request from a fork - whatever the fork is called (HOT-56) - comes from the target repository.
    In a VM of the session `git clone /workspace/bundles/<owner>/<name>/git.bundle /root/pr` (outside the mirrored `/workspace`) gives a clean checkout of `ref` with its file modes and the base commit.
    `agent a38 run` takes that checkout in the test VM of `test.run` (`docs/a38.md`).
    No credential reaches the workspace or the work VM; the protected names of a checkout stay packed in the bundle
- Type: `github.get_pull_request`
  - Steps: brief by default (HOT-52): one GraphQL query (`query BriefPull`, on the `graphql` budget, ADR-1052 section 2) for the pull request and the state of its head's check runs and statuses;
    REST is the fallback - for the whole read when the query cannot answer or the `graphql` budget is used up (no wait for it, ADR-1052 section 6), for the checks alone (as `github.get_checks`) when the query cannot name their state as REST does.
    REST reads `GET /repos/{r}/pulls/{n}` (KOR-48); only with `brief: false` or `body_offset` (REST only) `/files` (paginated) and `/issues/{n}/comments`;
    the full answer is cut to 48 KiB, what a session reads in one answer: the body first, down to one character, continued by `body_offset`/`body_next_offset` (not `truncated`), then the newest comments (the last one cut instead of left out, to at least one character), the last files, the title, then patches while they fit;
    with `body_offset` above 0 only one `GET /repos/{r}/pulls/{n}` (no files, comments or patches); `brief: true` with `body_offset` is `params_invalid`; each cut keeps the longest prefix or head whose JSON fits; a guest without `READABLE` gets the former order (comments before the body, the body cut to at least one character and `truncated`)
    Every answer asks GitHub for the pull request once, with the query or with `GET /repos/{r}/pulls/{n}` (ADR-2032).
    An open pull request whose `mergeable` GitHub still computes is answered with `mergeable` `null` and its `mergeable_state`, never read again in the same operation; `null` means unknown, never "no conflict", and a session reads it again with a later operation.
    Before all of this a brief read asks the hub (ADR-1417 addendum of 2026-12-21, `github.hubpull`): `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<the operation's session>`.
    For `kept` true the answer is the hub's state with `hub_read_at` and no request to GitHub; a guest without `HUB-PULL-STATE` gets it without `hub_read_at`.
    For `kept` false, and for `404` of a hub of before the route, the brief read goes to GitHub as described above.
    A hub out of reach, `429` or `5xx` fails the read `hub_unreachable` (retried); another refusal or an answer outside the contract fails it `upstream_error`.
    A full read asks the hub's mirror the same way (ADR-2032 S9b, #3054, `github.mirror`): the pull request from `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}`, its comments from `.../issues/{number}/comments`.
    Its files with their patches then come from `GET /repos/{r}/compare/{base}...{head}` with both commits named by their SHA, which the response cache keeps for good, so one head costs one request and a second read none;
    a comparison that does not list exactly the pull request's `changed_files`, or a pull request of more than 300, is read from `/files` as before, and so is one whose identity has no right to the `contents` (#3069).
    Each question names `right_age`, the seconds since GitHub answered the read it replaces to the same token in the same repository (`github.rights`, #3069): GitHub's own answer, a `304` included, is the only proof of the account's right, and a refusal ends it.
    Without one the hub answers `access`, the read goes to GitHub, and that answer is the next proof; the hub takes one of at most 600 seconds.
    `github.list_reviews` takes the head and GitHub's reviews from the mirror (`.../pulls/{number}/reviews`, S9c).
    Each part the hub does not answer is read at GitHub as described above; `projecting` is asked again after 1 s and 2 s first.
- Type: `github.create_branch`
  - Steps: `GET /repos/{r}/git/ref/heads/{from}` (or commit sha) → `POST /repos/{r}/git/refs`; through the fork (HOT-33, below): `POST /repos/{r}/forks` when there is none yet → `POST /repos/{fork}/merge-upstream {branch: from}` (a `from` that names a branch) → `POST /repos/{fork}/git/refs`;
    with a company account's GitHub App the token asks for `workflows: write` only when the new ref brings a change below `.github/workflows/` against the default branch or holds a file there that differs from the default branch's (`push.app_widens_new_ref`, ADR-681 §2)
- Type: `github.commit`
  - Steps: uses the snapshot taken in step 3 (no second export) → parent = head of `branch` at GitHub at check time, or the checkout commit if the branch does not exist → compare with the parent tree (`GET /repos/{r}/git/trees/{parent}?recursive=1`;
    blob and tree IDs computed locally in git object format, SHA-1 or - for a SHA-256 repository, the format of the parent's 64-digit ID - SHA-256) → each file's mode from the snapshot (HOT-62: the workspace's `100644`/`100755` for new files, and for existing ones while the directory holds git's modes, `checkout.modes_kept`;
    a mode-only change is a change) → dedupe fields include the local tree SHA → after acceptance UTF-8 texts without NUL inline as `content` (up to 2 MiB, ADR-798), `POST /git/blobs` for every other changed file → `POST /git/trees` with `base_tree` (+ deletions) → verify returned tree SHA = local (with inline texts:
    on a difference or a non-retryable refusal the texts as blobs, each content once, and the tree again; then `tree_mismatch`) → `POST /git/commits` (parent as determined);
    a company account's GitHub App (ADR-681 §4) sends only `message` (with the `Co-authored-by` trailers), `tree` and `parents` - no `author`, `committer`, `signature` - so GitHub makes `<slug>[bot]` author and committer and signs it;
    a commit only writes git objects (`contents: write`), also one that changes `.github/workflows/`: `workflows: write` is asked by the push that moves the branch (ADR-681 §2)
  - The parent's tree is the one the entries of that listing make: asked with a commit, GitHub's trees API lists its root tree and names the commit in the answer's `sha` (ADR-2032).
- Type: `github.push`
  - Steps: check fast-forward (`GET /repos/{r}/compare/{head}...{sha}` status `ahead`/`identical`; no request when the daemon made the commits since `head` itself, ADR-370 addendum of 2026-12-26) → `PATCH /repos/{r}/git/refs/heads/{branch}` `force:false` or `POST /git/refs` if missing; the push of a merge commit marks its preparation `pushed` (KOR-48);
    with a company account's GitHub App the pre-check compares the branch's head (or the default branch) with the commit and asks for `workflows: write` only when the push brings a change below `.github/workflows/` or the commit holds a file there that differs from the default branch's (`push.workflows_between`, ADR-681 §2)
- Type: `github.merge_base` (KOR-48, ADR-084 §4)
  - Steps: pre-check: `GET /repos/{r}/pulls/{n}` (open, head in the same repository or on the task's own branch of its identity's fork, whose writes go to that fork) → base tip `GET /git/ref/heads/{base}` → merge base `GET /compare/{tip}...{head}` (`up_to_date` when equal) → workspace protection (one export, compared with the head's tree and the stored digest;
    `workspace_dirty`) · executor: the trees of merge base, head and tip (`GET /git/trees/{commit}?recursive=1` each, ADR-2032) → `merge3.merge_entries` → contents from the base's, then the head's tarball, each member checked against its blob SHA (`GET /git/blobs/{sha}` for the rest,
    ≤ 1000) → line merges (diff3 style) → only what differs from the pre-check's export (`files/import?…&replace=true&changes=true`, HOT-52 stage 4; the whole tree when the guest refuses it or there was no export) → merged blobs of protected names `POST /git/blobs` → `runner.merge_prep` (migration `0027_merge_prep`) and `runner.workspace_state`; both pruned after 7 days by `retention`
    - A head in the repository itself with an identity that may only read it: the pre-check runs once more with the identity that writes the repository (`identity.WriterNeeded`, ADR-078 addendum of 2026-12-24), else `repo_read_only`; the merge commit and its push act with the identity of the preparation (`merge_prep.acted`).
    - The merge commit of such a head and its push never go to a fork (`commit._merge_here`, `push._merge_here`): when the preparation's identity does not act, their pre-checks ask for the writing identity the same way, before `fork.route`.
    - A generated list whose lines conflict is merged by its rows (`merge_lists`, ADR-3037); `github.rebase` does the same.
    - The contents come from the pre-check's export first, when there is one (`merge_base.fill`).
    - Then one Git fetch brings the missing blobs without a counted request (`objects.fetch`, ADR-370 addendum of 2026-12-26).
    - The tarballs are read only while more than 20 contents are missing after it (`BLOB_READS_CHEAP`), and the rest is read one blob at a time.
- Type: name rule (ADR-657; `github.vendor_names`)
  - Steps: pre-check of every type that sends a text (`text_gate.TEXT_FIELDS`: `github.comment`, `github.create_pull_request`, `github.update_pull_request`, `github.create_issue` and `github.update_issue` through `text_gate.issue_checked`, `github.commit`), after the identity resolution, before the repository check and before anything is written:
    a title, text, label or message that names a vendor or model of AI, carries a generated-with footer or a co-author trailer of AI is `params_invalid` with the pointer of the parameter and the message `vendor_names=<codes>: <field> line <n> column <m>: …` and the fix, registered as a local rejection.
    Backstop: `GitHubClient.request` refuses every `POST`/`PATCH`/`PUT`/`DELETE` whose body carries such a text (`vendor_names.OUTGOING`:
    pull requests, reviews, review comment replies, issues, labels, milestones, comments, git commits, tags, releases, statuses, check runs, commit comments, file commits and deletions through the contents endpoint, branch merges, the replacement of an issue's labels, the change, dismissal and submission of a review, the repository's description,
    and the query and the variables of a GraphQL request except its node IDs (`clientMutationId` is a free text and is judged), judged by the path of GraphQL's absolute URL; a path that is not in the list is not judged;
    tests compare the list with every write request to GitHub whose path is written in the call (below `/repos/` from all of `agent_runner`, any path from `agent_runner/github` and `agent_runner/ci`) and with every write request of `agent_runner/github` and `agent_runner/ci` whose path is held in a name) before it is sent - `client.TextRefused` (`unprocessable`, not retryable),
    which `ops.failure` makes `params_invalid` with the same message; blobs, trees and refs are not judged.
- Type: comment gate (ADR-382; pre-check of `github.comment`, `github.create_pull_request`, `github.update_pull_request` after the repository check and the name rule, `github.text_gate`)
  - Steps: first, for an A38 review comment with a pass lane, its model (KONZEPT E-80, `github.a38_models`): `GET /v1/device/tasks/{task}` of the session's own task at the hub (`device_api.session_models`:
    the `model_id` of every subagent session) → every pass lane's `model_number` one of them, `model` its label in the packaged model catalog, `provider` its family's provider (`PROVIDERS`), else `params_invalid` `a38_models: …`; a hub that cannot be read `upstream_error`;
    the three checked texts go to the name rule (`vendor_names.masked`, only in the record's title, lane and machine-block lines) and to the executor in the pre-check data (`a38_models`), which `comments.comment` sets as `vendor_names.PERMITTED` for its one `POST`; then a comment's text (`body`) against the team rule (one English sentence visible, the rest in `<details>`), without a request;
    a pull request text against its repository's rule of the pull request text (labels also for one sentence): `GET /repos/{r}/pulls/{n}` (base branch; `404`: the default branch; a new pull request: `base`) → `GET /repos/{r}/contents/{.github/,,docs/}CONTRIBUTING.md?ref=<base>` until one exists → its `Visible summary:` rule, else the team rule; a comment first by its kind (`text_rules.shape`;
    the markers read from the raw text, also inside code, as the guard reads them, KONZEPT E-80): report and review in one comment `review_mixed`, A38 review shape (also a line that starts with a review record's title `First review with`, `Second review with`, `Erster Review mit`, `Zweiter Review mit`, whatever follows, `text_rules.titled`,
    KONZEPT E-80) or review results (a result that belongs to the run named right before it, also in `<details>`) without machine block `review_unmarked`, local CI report block that `agent_cli.local_ci.parse_comment` refuses `local_ci_report_invalid`;
    an A38 review comment skips the visible rule, a valid report keeps the visible shape `agent a38 run` writes (`EN:`/`DE:`, a title and one sentence each) and review results in it are refused;
    a pull request text with a review block, a review record's title or review results is refused with `review_unmarked`, one with a local CI report marker with `local_ci_report_invalid` (`text_rules.pull_shape`, KONZEPT E-80) before its visible rule, and a given `title` of `github.create_pull_request` or `github.update_pull_request` is judged by `pull_shape` as well (pointer `/params/title`);
    after its summary a pull request text may show the sections `Production impact` and `Depends on` (also `Depends on / conflicts with`), in either order, each once and at most six sentences or lines, ending where a closed `<details>` outside any other starts, with no other heading (`#`, setext or HTML) after them (`text_rules.sections`, ADR-702:
    `section_unknown`, `section_repeated`, `section_too_long`);
    where the repository's `CONTRIBUTING.md` requires them (its `Title:` and `Required sections:` lines, ADR-702 amendment of 2026-12-14, `pull_text`) a title the operation sets needs the prefix `<8 hex> - ` (`title_prefix`, pointer `/params/title`)
    and a text it sets both sections with text, or `Production impact: none — docs only` for a Markdown-only pull request (`section_missing`, `docs_only_impact`),
    and, where its `Lines of` lines name them (ADR-702 second amendment of 2026-12-14, `text_rules.lines_of`), each line of a shown section once as `- <name>: <answer>` with an answer and a `none` with its reason (`section_line_missing`, `section_line_repeated`, `section_line_empty`, `section_line_none_reason`),
    Markdown-only read from `GET /repos/{r}/compare/{base}...{head}` (new) or `GET /repos/{r}/pulls/{n}/files` (existing; 500 or more changed files are not Markdown-only);
    a release pull request of the release automation is exempt; the same check runs in `github.merge` (`rights_denied`), in auto-merge (`criteria` false, attempt `refused`) and in the central watch (`text` of the report).
    Refusal: `params_invalid`, pointer `/params/body`, message `comment_rules=<codes>: <rule and fix per code>`; a read failure `upstream_error`
- Type: `github.comment`
  - Steps: `POST /repos/{r}/issues/{n}/comments` (issues and pull requests alike); with `a38_review: true` (FIX-02), and for every body with the A38 review marker (ADR-382), first `GET /user` (a company account's GitHub App: the bot's account ID of its record, no request, ADR-681 §5) and the A38 guard's verdict on the comment (`agent_cli.a38_review.check_comment`:
    the pull request, `REVIEW.md` at the base, the head commit time, the changed files, a declared ancestor's history): posted only when the guard would count it, else `params_invalid` with the guard's reasons and nothing posted; the result's `a38` names the run, the head, a second run's signal and `timings_ms` (`queued`, `account`, `check`, `post`, `total` from the operation reaching the runner);
    for every body with the local CI report marker anywhere, also inside code, or the name `DFX-LOCAL-CI` (`text_rules.kind` `report`, the guard's `looks_like_report`;
    KONZEPT E-80, `github.a38_report`) first the posting account as above and, in a worker thread, the A38 guard's own report gate: `fetch_pull`, the poster must be the pull request's author, `_active_policy` (the trusted `.github/a38.json` of the base;
    none: the guard's `not_configured` sentence), `readme_only.list_pull_files`, `_report_body_outcome` and, in enforce mode, the order to the defect-free Review 1 of the head (`review_rules_bound`, `_head_committed_at`, `first_review_on_head_at` with the comments, `report_review_order_reason`): posted only when it passes, else `params_invalid` with the guard's reasons;
    every unreadable fact or error of the guard's code refuses, a transient GitHub failure stays a retryable failure; nothing is posted before the check passed;
    a defect-free Review 1 of the current head on an open draft without `ci` gets `POST /repos/{r}/issues/{n}/labels {labels: [ci]}` first,
    written by the company App (`labeller.labeller`, ADR-1145 as amended 2026-12-22: an App whose installation names the owner and whose record the operation may act with by the identity rules,
    `labeller.may_act` with `identity.usable_in` and `identity.opens`, never another organization's: `not_this_organization`), then the comment with the author's account; a failed comment takes the label back with the App; no company App for the owner on the device, or a refused label, fails `upstream_error` naming the step, the writer and GitHub's status, and nothing is posted
- Type: `github.create_pull_request`
  - Steps: `GET /repos/{r}/pulls?head=<owner>:<head>&base=<base>&state=open` (existing ⇒ operation `succeeded` with that PR and `result.existing:true`, MCP status `duplicate` - unless the session opened it itself:
    the identity's own account is its author and GitHub's `created_at` lies in the span of a `POST` of the session whose answer was lost (`runner.creation_post`), then without `existing`; [16 §18.6](16-ci-runners.md#186-pull-requests-of-every-pool-device-decided-2026-12-05), `github.pulls`) → else `POST /repos/{r}/pulls` (a `422` "already exists": the same lookup);
    each `POST` is kept before it leaves and with how it ended (`runner.creation_post`); one whose end was not kept makes no find the session's own;
    while a `POST` of another session of the device may have opened it, the find stays `existing` until that one is known to have opened nothing or another pull request (`operations.creations`);
    CI counts only a result without `existing`, of the runner's own records the newest (spec 16 §17.3)
- Type: `github.list_issues`
  - Steps: `GET /repos/{r}/issues?state&labels&sort&direction&per_page&page` (one page; entries with `pull_request` are left out; `next_page` from the `Link` header)
- Type: `github.get_issue`
  - Steps: `GET /repos/{r}/issues/{n}` → `GET /repos/{r}/issues/{n}/comments?per_page&page` (one page; `comments_total` from the issue's `comments`; not with `body_offset` above 0);
    cut to 48 KiB, what a session reads in one answer (the body first down to one character, continued by `body_next_offset`, then the newest comments of the page, `truncated` and `note`, the last one cut instead of left out, on a page of several with `note` as well;
    on a page of one comment its text starts at `comment_offset` and a cut one goes on with `comment_next_offset`, not `truncated`); each cut keeps the longest prefix whose JSON fits;
    a guest without `READABLE` gets the former order (comments before the body, the body `truncated`) and no `comment_offset`
- Type: `github.create_issue`
  - Steps: `POST /repos/{r}/issues` `{title, body?, labels?}`
- Type: `github.update_issue`
  - Steps: `PATCH /repos/{r}/issues/{n}` with the given fields only (`state_reason` with `state`; `labels` replaces all)
- Type: `github.update_pull_request` (HOT-30)
  - Steps: `GET /repos/{r}/pulls/{n}` → `title`/`body`: `PATCH /repos/{r}/pulls/{n}` with exactly those fields → `labels`: `PATCH /repos/{r}/issues/{n} {labels}` (replaces all) with the session's account when the pre-check found that it may label (`may_label`: triage, push, maintain or admin in the `permissions` of `GET /repos/{r}`);
    else the company App (`labeller.labeller`) writes exactly the requested difference to the labels of the first `GET` (no further read), label by label:
    `POST /repos/{r}/issues/{n}/labels {labels: [<name>]}` for each added label, `DELETE /repos/{r}/issues/{n}/labels/{name}` for each removed one, never a replacement of the whole set,
    plus the gate's dispatch when `ci` is newly added (`app.GATE` only then; the hub's `label_forbidden` of `ci`, ADR-983, holds as before);
    no difference writes nothing; no company App for the owner on the device fails `upstream_error` naming the step and the reason;
    an added `ci` is written last, after every other write succeeded;
    a refused write fails `upstream_error` as `Label <name> refused by <writer>: <call> answered HTTP <status> (<kind>): <GitHub's message>` (masked),
    followed by `; already written: <+a, -b or nothing>; not written: <the refused write and the rest>.` (the earlier writes stay)
    → `draft` `true` on a pull request that is no draft: GraphQL `convertPullRequestToDraft` with the node id (on ADR-1298's allowlist: REST cannot change the draft state;
    `POST <api>/graphql`, for an API URL `<host>/api/v3` `<host>/api/graphql`) → `GET /repos/{r}/pulls/{n}` for the result; never a merge, review or close;
    `draft` `false` on a draft writes nothing (WP-29b of ADR-1932, ADR-1939): the hub decided Ready at the
    registration (check H3e on `ready_target`) and its own writer marks the draft ready; without the hub's acceptance
    (`checked.ready_target`, a hub below `limits.api` 9) `rights_denied` with `ready_rule=hub_outdated` and the log
    line `runner.github ready_refused`, checked right after the first read, before any write
    → with the hub's `pull_page` answer kept with the checks (pull request #2279), the `body` sent has the page address first, then exactly one blank line, every leading copy of it and every leading blank line taken off (`pull_page.put_first`);
    `github.create_pull_request` then writes the created pull request's text a second time with the address first (`pulls.page_line`, `PATCH /repos/{r}/pulls/{n} {body}`, nothing when it is first already);
    a refusal of that write is logged as `runner.github page_line ... outcome=refused:<kind>` and the creation's result stands; without the answer both write the text as before
- Type: Ready chokepoint of the GitHub client (ADR-1298, `ready_shapes`, `client.ReadyRefused`)
  - Steps: before every write request, after the name rule: a GraphQL `query` that names `markPullRequestReadyForReview` (any case, any whitespace inside, aliased or beside other mutations), any write to the list of pull requests without `draft: true` and any other write to a path of pull requests with `draft` other than `true`
    (a path of pull requests: one whose normalised reading of its percent escapes is as a whole `/repos/{o}/{r}/pulls[/{n}]` or `/repositories/{id}/pulls[/{n}]`, any case, with `/api/v3` or no prefix, `ready_shapes.pull_routes`; a path still escaped counts as a create)
    are refused before they are sent - since WP-29b no runner path sets a permit for them (the hub writes Ready, ADR-1939) -,
    and a REST create only under the CI controller's sealed release permit of exactly its repository, head and base, which `ready_shapes.release_permit` gives only for a release rule of the repository from its own branch (`ready_shapes.release_create`, 16-ci-runners.md section 18.2);
    the query string of every write (of its path or URL and its `params`, every decoded reading, keys and values; `ready_shapes.query_refusal`, shared with `web.request`) refuses when it names either mutation, or `draft` other than `true` on a path of pull requests;
    every GraphQL write whose query text contains `createPullRequest` or `revertPullRequest` anywhere (any case, also in a comment or a string) is refused and never permitted, draft or not: the platform opens pull requests over REST only;
    a GraphQL mutation goes out only when every top-level field of every mutation of its document is on the allowlist of the mutations the runner sends (`ready_shapes.ALLOWED_MUTATIONS`: `convertPullRequestToDraft` and `updateRefs` of `github.rebase`, since WP-29b;
    `ready_shapes.mutation_refusal`, read by `graphql_fields.mutation_fields`), judged only for a write to a GraphQL endpoint (`ready_shapes.graphql_path`: a last path segment `graphql` in any decoded reading, `/graphql` or `/api/graphql`, or a path still escaped)
    and there for a query of `graphql_read` whose text contains the word `mutation`; a REST body that merely contains the word goes out; a document it cannot classify is refused;
    an operation's refusal is `rights_denied` with `ready_rule=ready_not_permitted`;
    `web.request` refuses the same shapes in its formal check on any host (`vaultuse.web.ready_refusal`),
    and on a GitHub GraphQL endpoint (`ready_shapes.github_graphql`: `api.github.com` with `/graphql`, any host with `/api/graphql`, or a path still escaped) any mutation off the allowlist without the Ready mutation (`ready_shapes.web_mutation`), fail closed:
    a body whose decoded texts or strict JSON do not read to the end (escapes left, a key twice, too deep, no JSON) is refused, and every query text of the parsed body is classified, whatever its raw text names;
    on any GraphQL path of any host (`ready_shapes.graphql_path`) such a body is refused too, on any path a body nested too deep, and the three names are judged on the decoded strings and keys of a parsed body as well (`ready_shapes.web_body`);
    on every other host and path (another service's GraphQL API, every REST write) only `createPullRequest`, `revertPullRequest` and `markPullRequestReadyForReview` in any text are refused
- Type: `github.list_pull_requests`
  - Steps: `GET /repos/{r}/pulls?state&base&sort&direction&per_page&page` (one page; `next_page` from the `Link` header)
    The open ones by their creation come from the hub first (`GET /v1/device/github-mirror/{owner}/{name}/pulls`, ADR-2032 S9b, #3054), and GitHub is asked only for what the hub does not answer.
- Type: `github.request_connection`
  - Steps: no GitHub call: `{login}` of the task owner's credential
- Type: `github.get_job_logs` (ADR-552)
  - Steps: the runs: `GET /repos/{r}/actions/runs/{run_id}`, or the head of `GET /pulls/{n}` / the commit of `GET /commits/{ref}` → `GET /actions/runs?head_sha=<sha>` (newest 20) → per run `GET /actions/runs/{id}/jobs` (paginated), the failed jobs (at most 20) → per job `GET /actions/jobs/{id}/logs`:
    GitHub's redirect to the plain text log followed once without the token (any `https` URL without credentials, `client.log_allowed`), streamed into the excerpts (`github.joblogs`) in pieces off the event loop (`bulkio.run`), at most 64 MiB per log; `404`/`410` of a log → `log: "missing"`
    With `number` or `ref` the head and its runs come from the hub first (`GET /v1/device/github-mirror/{owner}/{name}/actions/runs`, ADR-2032 S9e, #3054, `github.mirror`), and the jobs are then asked only for the runs the hub names `failed`.
    What the hub does not answer, and `run_id`, is read at GitHub as described above.
- Type: `github.rerun` (ADR-552)
  - Steps: pre-check: `GET /repos/{r}` → `GET /actions/runs/{run_id}` (finished) → the pull requests of the task (`results.task_pulls`: this device's `github.create_pull_request` operations, then the hub's registration) → `GET /pulls/{n}` until one's head repository and branch (or head commit) are the run's;
    registration: these facts as `rerun_target` (towards a hub with `limits.api` 20), on which the hub decides (H4d, rule E-76, ADR-3800): `rights_denied` with its reason, whose sentence the pipeline names; towards an older hub a run that is not the task's own is `rights_denied` on the device ·
    the run's attempt is a dedupe field · executor: `GET /actions/runs/{run_id}` again (a higher attempt: started already, success) → `POST /actions/runs/{run_id}/rerun-failed-jobs` or `…/rerun`; `403` without an access step, `409`, `422` → `rights_denied`
- Type: `github.workflow_dispatch` (ADR-1259)
  - Steps: formal checks: the form (`checks.TYPES`), then the operation's contract itself - the allowlist of workflows, the hard deny and no release branch, `refs/`, `heads/`, `tags/` or `remotes/` name or SHA as `ref` (`contracts/workflow-dispatch.json`, the runner's byte copy and the guest's validator, `operations.contract`; `params_invalid`; rule E-76) ·
    pre-check: `GET /pulls?head=<owner>:<ref>&state=open` (the open ones with head repository `r` and head branch `ref`, the default branch from the first one's base repository; none: `GET /git/ref/heads/{ref}` for the dedupe head, `404` → `not_found`, and nothing more is read) →
    `GET /contents/.github/workflows/{workflow}?ref=<head sha>` (`404` → `not_found`; the trigger `workflow_dispatch` outside a comment, else `rights_denied`) →
    `GET /compare/refs/heads/<default branch>...<head sha>` (`per_page` 1; the fact `workflow`, ADR-1259 amendment of 2026-12-21: the file listed as added or copied `new`, listed otherwise, also as the former name of a rename, `changed`) →
    for a file not listed or only as the source of a copy `GET /compare/<head sha>...refs/heads/<default branch>` (`per_page` 100): the file not among the default branch's files, or a first-parent chain of its commits from the tip to the merge base, `same`, else `changed` (the walk assumes merge commits or squashes on the default branch; ADR-1259 names the risk of a rebase merge);
    never the pull request's base; the device refuses nothing by the fact; no common history → `not_found`, 300 files of the branch or more than 100 commits to walk → `size_exceeded`, no or another merge base, no file or commit list, a commit count that does not match the list, no unique tip, a first-parent chain that cycles → `invalid_response`);
    the head commit is a dedupe field · registration: their link tags and the fact `workflow` as `dispatch_pull` (towards a hub with `limits.api` 4);
    the hub decides (H4c, rule E-76): a `changed` or `new` workflow, or no link of the task among the tags, is `rights_denied` with its reason (`dispatch_pull:{refused}`, whose sentence the pipeline names), else it answers the tag it matched, which the pipeline keeps with the checks ·
    executor: the hub's tag is one of the registration's (else `upstream_error`, `decision_missing`, nothing read or started) →
    `GET /git/ref/heads/{ref}` (a tip other than the checked head → `rights_denied`) → `POST /actions/workflows/{workflow}/dispatches` with `ref` as `refs/heads/<ref>` (a bare name GitHub may resolve to a tag), `inputs` and `return_run_details: true` (`204` → `run_id` null with `note`); `403` without an access step, `409`, `422` → `rights_denied` →
    with a run ID `GET /actions/runs/{id}`: a run of another head → `POST /actions/runs/{id}/cancel` and `rights_denied` naming the run
    a run whose head GitHub does not name yet is kept, read once and named in `note` (`UNCONFIRMED`; ADR-1259 amendment of 2026-12-23)
- Type: `subagent.request`
  - Steps: hub returns `child_session_id`; runner starts the child (§13)
- Type: `task.set_title`
  - Steps: device-authored `task.meta` event (target of ADR-538 §4a, last steps of P7: note in §6.5)

Rate limits: honour `Retry-After`, `x-ratelimit-remaining = 0` → wait until reset (≤ 60 s else retryable failure).
Before that the budget scheduler of [ADR-798](../adr/798-github-limit-never-holds-up-work.md) admits every request by
its lane: writes always (and every further request of a step that sent a write to a repository or a GraphQL mutation;
not the mint of an App token), background work (the conflict watch, outcome reads, the auto-merge facts of the watch's rounds) only above 30 % of the quota owner's budget, reads
only above 5 % and, below 50 % while the budget would not last to the reset at its pace, only within their session's
even part of the window (a session's own reads; neither background work for it nor its writes are counted) - while the
hub's view names the floor of the fair share (`floors.fair`, ADR-1051 addendum of 2026-12-23), only below that floor,
above which the reads' own demand until the reset is covered; a held request
is a retryable `rate_limited` failure until its next check, never past the reset - for the fair share until the budget
is on pace again (below the hub's `fair` floor at most until the view that named it runs out), below a floor of the hub's view at most until that view runs out, below the daemon's own floor at
most `quota.OWN_FLOOR_RECHECK_S` (`quota.Budget.recheck`, ADR-1051 addenda of 2026-12-21 and 2026-12-22), when the
scheduler admits it or holds it again - (held or waited by the pipeline, §12 step 3).
The repository and the checks of a commit named by its SHA are answered from
the kept answer for 5 min and 60 s (never for the gates of `github.merge`, never a repository answer without push
permission - except a GitHub App's, which writes what its installation grants, never by that answer, so its read
token's answer is kept whatever its `permissions.push` says: `quota.keeps` with `app`, ADR-1052 section 1), any write
of the daemon to the repository ends that, and a `GET` already on its way for the same key and URL is joined; the key
of the kept answers is the token's digest, for a GitHub App's installation tokens the App, the installation, the
repository and the permission set every token of that key shares (ADR-809 section 1) - for the reads of every
operation type the one permission set of the read token, so they share one key per installation and repository
(ADR-1052 section 1).
Since 2026-12-23 (#2272) a write of content (`quota.CONTENT_WRITES`) leaves the repository's own answer kept, every other write of the daemon to the repository still ends it, and the answer of an empty repository (`size` no int above 0) is never answered from the kept answer, a GitHub App's neither.
The conflict watch's rounds (`github_pr_watch`) read their pull requests and the tips of their branches with one GraphQL query
per repository and key on the `graphql` budget, REST for whatever it cannot answer (`github.pullbatch`, ADR-809
section 3).
GitHub's webhooks ([ADR-798](../adr/798-github-limit-never-holds-up-work.md) addendum 1, `github.events`, platform devices only): the
daemon reads `GET /v1/device/github-events` on every hint `github_events` and at least every minute, opens each
event's routed fields with the platform key of its `epoch` it holds (`04-crypto.md` §4.15; an event that does not open
here changes nothing and is logged `open_failed`, the slow fallback covers it); each event ends
exactly the kept answers it can change (the checks of its commit, or - a `push` - the whole repository) and wakes the
waits for the checks of its commit; while the feed names a hook of the repository's owner that GitHub delivered to
(three minutes after its last answer, and only while the device holds the key of the epoch the answer names and every
event of the answer opened) the repository and the checks of a commit are answered from the kept answer for
10 min (the slow fallback; a pull request never), and a `push` or `pull_request`
event starts the next tick of `github_pr_watch` (every `events.TICK_S`, 120 s) early (at least 15 s after the last).
Since 2026-12-23 (#2272) a `push` ends every kept answer of the repository except its own answer (`GET /repos/{r}`), which an event about the repository's settings (`events.SETTINGS_EVENTS`) ends.
`github.get_checks` with
`wait_seconds` (≤ 1 800) waits while the checks are `pending` for such an event, reads again after it or after the
fallback time (10 min live, else 60 s), and answers `wait_ended` `finished`, `no_checks` (a commit without checks is waited for until a read after the fallback
time still finds none), `timed_out` or `restart` (a drain began;
checked at least every 30 s).
Each read of the checks, also the ones of the wait, asks the hub's mirror first (`GET /v1/device/github-mirror/{owner}/{name}/checks`, ADR-2032 S9e, #3054) and GitHub only for what the hub does not answer.
Error mapping of every GitHub type: `401` → `github_not_connected` (token revoked or expired; in a formal check that
reaches GitHub this holds the operation for a new connection, §12 step 3); `404` → `not_found`; `410` (issues disabled in the repository) → `not_found` with
"Issues are disabled in this repository."; `403` with `x-github-sso: required…` → `upstream_error` with a message
that an organisation requires SSO authorisation of the token (the URL of the header is never kept); other `403` →
`upstream_error`.
Every executor works with both kinds of connection (device flow and existing token, §11.4).
Every GitHub request carries `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, timeout
30 s, no redirects except for tarball downloads (to the codeload host of the configured web URL) and job logs (to the
`https` storage URL GitHub names, without the token; ADR-552).

### 12.2 Operations without a VM; `mail.find` (KOR-74, ADR-099)

**Rule.**
What can be a platform operation needs no VM.
A session gets a work VM or a browser VM only for what really
needs one (its own code, a build, a test, a page in a browser).
Everything the device can do itself with a credential
the session must not see - reading a mailbox, a GitHub call, asking a person - is an operation executed by the runner
on the device, recorded and audited like every operation, with the credential opened on the device for that one use.
A new need of sessions is checked against this rule before a VM tool is offered for it.

`mail.find` (`agent_runner.mail`):
- **Which mailbox.**
  `GET /v1/device/mailboxes?wg_id=<session's workgroup>` lists the candidates (the hub's plaintext
  mirror).
  A record is used only when it verifies and opens under its owner's `CK`, its **sealed** `use.wgs` names the
  session's workgroup and its owner has explicit `read`/`write` access there on the verified membership log now.
  The
  session names it by `name` or ID; anything else is `not_found` with the names released there and the remedy
  ("Its owner releases a mailbox in the settings under Mailboxes or with agent-platform mailbox release.").
- **One look** (`mail.reader`, in a thread, one connection per look): implicit TLS on the mailbox's port with the
  device's trust store, 30 s per connection and command; `LOGIN`; for `INBOX` and the spam folder (`\Junk` flag, else
  its name) `EXAMINE`, `UID SEARCH` (`FROM`, `SUBJECT`, `SINCE`/`BEFORE` a day wider than asked), headers of the
  newest 200 hits (`BODY.PEEK[HEADER]`, `INTERNALDATE`, `RFC822.SIZE`), the exact arrival window, the `limit` newest of
  all folders; with `body` or `id` the mail up to 1 MiB (`BODY.PEEK[]` partial): the plain-text part or the HTML
  reduced to text (at most 12 000 characters) and the distinct `http(s)` links (at most 20 of at most 2 000
  characters); always `LOGOUT`.
  Nothing is marked read, moved, deleted or sent.
- **Waiting.**
  `wait_seconds` > 0: a look every 5 s until a mail matches (arrived at or after `since`; without
  `since` at or after two minutes before the request) or the wait ends (`messages: []`, `timed_out: true`, no
  failure).
  The guest's `request_operation` waits `wait_seconds` + 20 s (at most 320 s) for this type, so the session
  does not poll; a guest before 0.7.0 answers `pending` after 20 s as for every operation.
- **Answer** at most 200 KiB (texts of the oldest answered mails are left out first, `text_truncated`).
- **Failures**: `upstream_error` for a refused sign-in or command (the sentence never carries a server answer),
  `timeout` (retryable) for a server that does not answer, `not_found` also for an `id` that is gone,
  `hub_unreachable` (retryable) when the list cannot be read.
- **Audit**: the outbox item `audit` `mail.read` (target `credential`/the mailbox ID) with `{operation_id, owner_id,
  folder, count, waited_seconds, timed_out, result}` after every look that reached the mailbox - never an address,
  subject, text, link or the password.
  The password lives only in the opened body for the operation and is cleared
  after it; it is never logged.
- Many `mail.find` run at once, each in its own thread and connection (bounded by the runner's worker threads); no
  VM, slot or queue.
- **The provider's own sign-in** (ADR-904 stage S2c, `mail.oauth`): a mailbox whose body holds `oauth` (token
  address, the owner's client ID and secret, refresh token, scope) in place of `imap_password` gets, once per
  operation and before the first look, a short-lived access token from `mail.oauth.access(context, mailbox,
  operation_id)` - the one function of the mailbox path every operation on a released mailbox uses (the writing
  operations of stage S2a are to adopt it in a later step; until then they refuse such a mailbox).
  First the hub decides the use (`POST /v1/device/mailboxes/{id}/use`, 03-api.md
  §6.1): it allows only the device rule E-62 names - on a platform device the central executor, never the runner
  device the session runs on - and its `403` is `rights_denied` before anything is sent (`hub_unreachable` when the
  hub cannot be asked).
  The token address must be `https`, and the token address's host and the
  IMAP host must resolve to public internet addresses only (the rule of `web.request`, §12.3b; `rights_denied`
  otherwise, before anything is sent); the token request (`grant_type=refresh_token`, 30 s, no redirect, no proxy,
  the device's trust store, the answer read up to 64 KiB) and every IMAP connection go to the first checked address
  with the host as the TLS server name, and the sign-in is `AUTHENTICATE XOAUTH2`.
  `invalid_grant` is `upstream_error`
  "… its owner signs in again with agent-platform mailbox signin --id <id>." (not retryable), `invalid_client` and
  `unauthorized_client` name the owner's client registration, any other answer without a token is `upstream_error`
  (retryable for `5xx`, `429` and a `200` out of form), no answer in time `timeout`, a connection or TLS failure
  `upstream_error` (retryable).
  A failure here is audited like every outcome (`mail.read` with `count` 0; `result`
  also `rights_denied` and `hub_unreachable`).
  A rotated refresh token is sealed back before the token is used: the opened body with the
  new refresh token as the record's next version under the owner's newest `CK` epoch (author the device), one `PUT
  /v1/device/mailboxes/{id}` naming the operation (03-api.md §6.1; the hub decides), and a fact line
  `runner.mail_oauth rotation_unsaved` when it is not stored (a `version_conflict`, a refusal, a hub out of reach) -
  no second write (rule E-76), the record keeps the replaced token (the residual of ADR-904 S2c), the read goes on.
  The device caches no token and
  schedules nothing; no token, secret, token address or IMAP host appears in a message, log line, audit row or
  answer.
  The automatic login of a subscription and `mailbox.check` sign in with a password only; a mailbox with `oauth` is no
  login mailbox for them.

`mail.draft`, `mail.send`, `mail.label` (ADR-904 stage S2a; `agent_runner.mail.executors`, `writer`):
- **Which mailbox**: as `mail.find`.
  **The hub decides** (rule E-76): before anything is opened towards the mailbox
  the device asks `POST /v1/device/mailboxes/{id}/write-use` with the session and the operation (`mailboxes.use`); a
  refusal ends the operation `rights_denied` (with the reason's sentence), `not_found` or `hub_unreachable`
  (retryable); while the answer names `held_until` the device does nothing else and asks again after the hub's
  `retry_after_seconds` (1-60; the hub's schedule, `agent_hub.vault.hold.ASK_AGAIN_SECONDS`, the one hold of
  `mail.send` and `telegram.send`); an answer without a decision, or one that holds without a valid
  `retry_after_seconds`, is `upstream_error` with `decision_missing` (never a schedule or default of the device's own,
  ADR-820 §4) - read as for `telegram.send` (`agent_runner.operations.hold.held`).
- **Mechanics** (`writer`, in a thread): implicit TLS with the device's trust store, 30 s per command; the folder by its
  RFC 6154 flag, else its usual name; `APPEND` of a draft with `\Draft \Seen`; SMTP sign-in with the IMAP user and
  password, then the copy in the sent folder unless `smtp_saves_sent` (a lost copy is `sent_copy: false`, no failure);
  `UID STORE` and `UID MOVE` (a server without `MOVE` is `upstream_error`, nothing is copied).
- **Before the hub is asked**: a mailbox with an IMAP password - one with the provider's own sign-in (`oauth`, stage
  S2c) is `upstream_error` (`executors.PROVIDER_SIGN_IN`, nothing asked, sent or stored) until a later step adopts
  `mail.oauth.access` for these operations -, the SMTP server of the record (`mail.send`) and the mail composed and
  serialised once
  (text that cannot be encoded - the formal checks refuse a lone surrogate in subject or body first -:
  `params_invalid`, nothing asked or sent).
- **Failures**: `not_found` (no such folder or mail), `upstream_error` (sign-in or command refused - a refused sign-in
  or a server without one says nothing was sent or stored -, the SMTP server refused every recipient, no SMTP server in
  the record, TLS), `timeout` - retryable for `mail.label` and for a server that could not be reached at all (nothing
  left the device, `writer.NotSent`); a draft or
  a send whose server stopped answering is not retried and says what to check, and a `mail.send` found `executing`
  after a restart ends `timeout` without a retry (`pipeline.INTERRUPTED_TEXTS`).
- **Audit**: the outbox item `audit` `mail.write` (target the mailbox) with `{operation_id, owner_id, action,
  recipients, result}` for every outcome after the mailbox was chosen - never an address, subject, body, flag or folder.

### 12.3 `dfx.debug`: the DFX debug endpoint (DBG-01, ADR-110)

`dfx.debug` (`agent_runner.dfxdebug`), read only:
- **Whose sign-in** (`dfxdebug.access`, pre-check and again at the execution): the task owner's `dfx_debug` record
  (the device route `/v1/device/credentials/{owner}/dfx_debug`, cached like every record), for every turn of the
  owner's task whoever started it (KONZEPT E-72 point 3A, ADR-636; `rights_denied` only for a session without a known
  owner), the record
  verifies and opens (`not_found`: no record or one that does not verify or open names
  `agent-platform credentials set-dfx-debug`, a record whose `CK` this device does not hold names a device that holds
  it), its **sealed** `use.wgs` names the session's workgroup and the owner has explicit `read`/`write` access there
  now (`rights_denied` naming the release) and the released body is usable (`rights_denied` naming
  `set-dfx-debug`: store it again); `hub_unreachable` when the record cannot be read.
- **Checks** (`dfxdebug.dto`, formal step 1): the DTO's form and the bounds of the WHERE tree (depth ≤ 5, ≤ 200
  nodes, ≤ 50 leaves, ≤ 5 children, `IN`/`NOT IN` ≤ 100 values, `IS NULL`/`IS NOT NULL` without a value, strings
  ≤ 1024 characters), iteratively.
  Tables and columns are the endpoint's allowlist.
- **Bounds** (`dfxdebug.limits`, in the pre-check, so for the tool `dfx_debug` and `request_operation` alike): per
  task owner over all the owner's sessions on the device at most 2 admitted queries open at once (`received`,
  `accepted`, `executing`) and at most 20 admitted in the last 60 s (not counted: `rejected`, `denied`, `expired`);
  beyond that `limit_exceeded` with what to do, and nothing reaches the API.
  The check takes
  `pg_advisory_xact_lock` on the owner, counts the owner's admitted queries in any order of creation or commit and
  sets `operation.dfx_admitted_at` (migration 0046) in the same transaction; a query refused by the guest
  (`local_error`), the access check or the bound (`checked.error`) is never admitted and never counts.
- **Query** (`dfxdebug.client`): `POST {api_url}/auth/signIn {address, signature}` → `accessToken`, then
  `POST {api_url}/support/debug` with the DTO and the bearer token; 30 s per request, no redirects; the token exists
  only in the call's frame.
  There is no other request (no `poll`).
- **Answer** `{table, keys, rows, rows_total, truncated}` at most 200 KiB (the last rows are left out first).
- **Failures**: `400` → `params_invalid` with the endpoint's message; `403 PII_READ_LIMIT` → `limit_exceeded` with the
  endpoint's message and when its daily count of persons starts again; `403 Endpoint disabled` (process
  `SupportDebug`) → `upstream_error`, never retried; other `401`/`403` → `upstream_error` (Debug role); a refused
  sign-in → `upstream_error` (renew the signature); `429`/`5xx` → `upstream_error`, retryable; no answer →
  `timeout`, retryable.
  Messages pass as printable ASCII with address and signature replaced by `[hidden]`.
- **Audit**: the outbox item `audit` `dfx.read` (target `credential`/the sign-in record) with `{operation_id,
  owner_id, table, filter, rows, result}` after every attempt that reached the API; `filter` names the WHERE tree's
  columns and operators, never a value; `rows` is `rows_total`, the number of rows the endpoint answered (also when
  the answer is truncated), 0 after a failure.

### 12.3a `loki.query`: the production logs through the hub (LOKI-01, ADR-775)

`loki.query` (`agent_runner.loki`), read only; the hub runs the query, this device holds no login of the log store
(rule E-62):
- **Checks** (`loki.window`, formal step 1): `query` printable ASCII 1–2048; either `since_minutes` (1–1440, default
  60) or `start` and `end` (`end` ≤ now + 60 s, `end` > `start`, at most 24 h apart, `start` ≥ now − 30 days, a valid
  calendar time; the valid times, the order and the span are `queries.analysis_api.period` with these bounds);
  `limit` 1–1000 (default 100), `direction` `backward` (default) or `forward`, `step` 1–3600; `params_invalid` with a
  pointer to every field concerned.
- **Which model** (`loki.access`, pre-check and again at the execution): only a session whose recorded model access
  (`runner.session.model_access`) is one of the owner's own accesses (`api_key`, `subscription`;
  `loki.access.PERMITTED_ACCESS`) of a program of a permitted provider family (`provision.LOG_PROVIDERS`: the first and
  Codex's, ADR-775 §3 as amended on 2026-12-23); the platform access or an unknown one is `rights_denied`
  ("Production logs may only be read by sessions that run on an own model access of the first or the second agent
  program ..."); and only while every session of the task that has not
  ended (`stopped`, `failed`) is on such an access too, else `rights_denied` (`loki.reads.task_outside`); a session in
  state `resuming` counts as outside whatever its `model_access`.
- **Logs kept** (`loki.reads.task_read`, `model.ordered.outside`): once a `loki.query` of a task is executing or
  succeeded (its row in `runner.operation`; no runner migration), the runner's check refuses an order that would start
  or resume a session of the task on the platform access (`access_refused` `logs_read`, §10.1) - the hub orders none
  for such a task anyway (`agent_hub.models.access`, ADR-818); a query that ended `failed` stops counting.
  That row is the device's own mark
  until the next desired state: the lasting mark is the hub's `logs_read` on the task's session entries (derived
  from `hub.log_query`, `model.policy.logs_read`), which outlives the task's close, the wipe of a closed task and a
  move to another device.
- **Execution** (`loki.executors`): `POST /v1/device/loki/query` `{operation_id, session_id, attempt, params}`; the
  hub's `{outcome: "ok", result}` is the result, its `{outcome: "failed", code, message, retryable}` the failure; at
  `{outcome: "pending"}` (the runner announces `loki.pending`, ADR-1191) the query runs at the hub and the executor asks
  again with the same body every 0.25 s, also after an ask the hub did not answer; all of it ends after 40 s, also
  inside an ask under way, as `hub_unreachable` when at least one further ask failed and none was answered, else as
  `timeout`, both retryable; an
  answer outside the contract is `upstream_error`; a hub that cannot be reached or answers `429`/`5xx` is
  `hub_unreachable`, retryable; any other refusal of the hub (`404` for an operation it does not know of this
  device's session, `400`, `403`) is `upstream_error` naming the hub's code, not retried.
  The hub's own check of the task's sessions can see a session before the report that names its access arrives (the
  reports go through the outbox, the query by its own request): that refusal is `rights_denied` with `retryable`
  true, so the pipeline tries it again after `RETRY_DELAYS` as a new attempt.
  The release of the workgroup,
  the bounds, the record and the audit `loki.read` are the hub's (03-api.md section 6.1).
  Nothing of the result is
  logged on the device.

### 12.3b `web.request`: a web request with an agent vault item (ADR-904 stage S1b, ADR-101 decision 2)

`web.request` (`agent_runner.vaultuse`), class `write`; the session names a vault item by its ID and never gets its
secret.
The device that executes it is the one rule E-62 names, and the hub checks that again at the use: for a session
on a platform device the central executor that serves the workgroup (the hub routes the type to it like the other
credential types, `central.store.needs_credential`, once a runner hands such operations over, ADR-538 step P4), never
the runner device; for a session on a device of an organization that device (the recorded exception of ADR-538
section 6).
While no central executor serves the workgroup, the session's runner device asks and the hub refuses it the
item (`403` without a reason): the operation fails `rights_denied` with that sentence and nothing is sent.
- **Checks** (`vaultuse.web.check`, formal step 1): `url` https on a host name or IPv4 address, no user part, no
  fragment; no `body` with `GET`/`HEAD`; no `Host`, framing, `Accept-Encoding` or hop-by-hop header and each header
  name once; `params_invalid` with a pointer to every field concerned.
- **The item** (`vaultuse.item`): `POST /v1/device/vault/items/{id}/use` `{session_id, tool: "web_request"}`; the hub's
  `403` with `detail.reason` is `rights_denied` naming the reason and the owner's remedy, `403` without one the device
  rule, `404` `not_found`, `429`/`5xx` or no hub `hub_unreachable` (retried), any other refusal `upstream_error`.
  An item
  of another kind than `api_key` or `login` is `params_invalid` before anything is opened.
  The record opens only when
  the answer and its header name the item, its collection and kind; the author is a writer of the collection (personal:
  the owner or an active agent of the owner, never a device; workgroup: a user with write access; organization: an
  admin - in a state of the verified log in which the collection's epoch was the record's); the signature verifies;
  the device holds the collection's key of that epoch; the fields fit the kind - else `not_found`, never used.
- **Placement and origin** (`vaultuse.web.prepare`): the item's owner fixes where the secret goes; the session may at
  most choose with `place` among the places the owner named (`params_invalid` otherwise).
  `api_key`: in the header
  of its `header` field with its `prefix` field (default `Bearer ` for `Authorization`), and/or in the query parameter
  of its `query` field; an item naming neither goes in `Authorization: Bearer`.
  `login`: basic authentication.
  The
  item's `url` must name the request's origin (scheme, host, port) - an item without `url` is never sent
  (`rights_denied`) - and the secret's header or parameter must not be given by the session as well.
- **The request** (`vaultuse.web.send`): every address of the host is public (`is_global`, no multicast; IPv4-mapped
  addresses as IPv4; NAT64, 6to4 and IPv4-compatible addresses refused), else `rights_denied`; the connection goes to
  the first checked address with the host as `Host` and TLS server name (certificate verified with the process's TLS
  context, `httpshare.tls_context`), without an environment proxy and without following a redirect; one deadline of
  `timeout_seconds` for everything; `Accept-Encoding: identity` and the body read as received, at most 1 MiB - an
  answer in another `Content-Encoding` is `upstream_error`, never decompressed; records of the HTTP client's loggers
  (httpx and httpcore) that hold a secret in flight are dropped.
  The answer's headers (at most 50, values at most
  1024 characters) and body (UTF-8, within 200 KiB) are masked before they are cut: the secret as it is, URL-encoded,
  Base64 (also `username:password`) and JSON-escaped becomes `[hidden]` (`masked` counts them); when the read stopped
  at its bound, the last bytes that could hold the start of a secret are dropped first.
  Any HTTP status is a result;
  no answer in time is `timeout`, a connection, TLS or name failure `upstream_error`, both retried only for `GET` and
  `HEAD`; an answer in another encoding and an address the HTTP client refuses are `upstream_error` and never
  retried (each retry would fail the same way and send the secret again).
  No failure message carries the address, a
  header or the secret.
- **Audit**: the hub writes `vault.use` for each use; after the item opened, each attempt writes `vault.web_request`
  through the outbox (target the item: scope, method, host, status or null, bytes read, outcome) - never the secret,
  a header, the path, the query or the body.
  Nothing of the item or the answer is logged on the device.

### 12.3c Vault items in work and test VMs (ADR-904 stage S1c, decision 3; ADR-101 section S1c)

`workvm_exec` and `test.run` take `vault` = 1 to 16 items `{item, name, as}` (`agent_runner.vaultuse.vm`; 13-work-vm.md
sections 3, 5 and 12.1).
The device that runs the job asks the hub for each item with the session and the tool -
`work_env` (a job's environment), `test_env` (a test run's environment) or `vm_file` (a file in either) - through the
use route of §12.3b (`vaultuse.item`, with the sentences of the VMs, `vm.WORDS`); the hub decides at every use, also
the owner's release of the item for this task (reason `vm`).
- **Checks**: the names distinct and none also in `env` (`params_invalid`, before any VM is used); `target: "mac"`
  takes no item (`params_invalid`, `mac.manager.NO_VAULT`).
  Kinds: `api_key` (its key), `login` (its password),
  `secure_note` (its text); the hub refuses another kind for a VM tool (reason `kind`; the device decides no kind and
  only carries the hub's answer out, `vm.VALUE`); a NUL in a value placed as an
  environment variable `params_invalid`.
- **When**: `workvm_exec` right before its job starts, after the VM's helper answered `version` with at least
  `jobs.VAULT_HELPER` (6; else the tool error `unavailable` with `manager.OLD_HELPER`); `test.run` asks the hub
  before its run VM is obtained without opening anything (`vm.precheck`; a refusal fails the operation with its code
  and reason, nothing runs) and opens the items only in the VM's turn, after the helper check and right before the
  job starts (`TestRuns._open_vault`): an older helper ends the run `error` with reason `vault_helper`, a refusal of
  the hub then - a revocation, the end of the release or another writer during the queue wait - with
  `vault_refused`, each with its sentence as `tail` and nothing started.
  A refusal of `workvm_exec` is the tool error of its code
  (`manager.VAULT_ERRORS`: `rights_denied` `forbidden`, `not_found`, `params_invalid`, else `unavailable`).
- **Into the VM**: the values only in the job spec on the standard input of `workvm-job start` over the VM's SSH
  channel - never an argument, a file of the runner, an event or a log line (`runner.workvm vault_placed` names the
  count).
  The helper keeps them in the VM's tmpfs and masks them in the output (13-work-vm.md section 5).
- **Rule E-62**: before package P7 of ADR-538 the work and test VMs have no boot key; the hub answers items only to the
  device rule E-62 names.
  On a platform device that is the central executor, not the runner, so the runner is refused
  (`403`, `vm.WORDS.central`) and nothing is placed; on a device of an organization (ADR-538 section 6) that device
  places them, and its runner process holds the plain value in memory while it does - the residual of ADR-101
  section S1c.
  A `test.run` the hub placed on another own device of the organization has its items opened there: the source names
  their IDs with the run's ticket (`runplace.source`), and the hub answers the target for exactly these while its
  attempt runs (ADR-1776 section 5).

### 12.3d SSH keys forwarded into a work VM job (ADR-904 stage S1d, decision 9; ADR-101 section S1d)

`workvm_exec` takes `ssh_keys` = 1 to 4 distinct items of kind `ssh_key` (13-work-vm.md sections 3 and 5).
The keys
never go to the VM: the device opens them in its memory and answers the SSH agent protocol for the job's agent socket.
- **Checks**: `SSH_AUTH_SOCK` not also in `env` or `vault` (`manager.SSH_CLASH`, `params_invalid`, before any VM is
  used); `target: "mac"` takes none (`mac.manager.NO_SSH`); the journal's rule bounds the list (`journal.MAX_SSH_KEYS`).
- **When**: right before the job starts, after the VM's helper answered `version` with at least `jobs.SSH_HELPER` (7;
  else `unavailable` with `manager.OLD_SSH_HELPER`), each key is asked from the hub with the tool `ssh` through the use
  route of §12.3b and opened (`vaultuse.ssh.open_keys`, the sentences `ssh.WORDS`; a key that is encrypted or not
  Ed25519, ECDSA P-256/384/521 or RSA, or host entries that are not known_hosts lines: `params_invalid`), then
  `workvm-job agent <job>` starts as a long-lived process over the slot's `limactl shell` (`Deps.spawn`) and must answer
  its ready frame within `sshagent.READY_SECONDS` (10 s; else `unavailable` with `manager.SSH_RELAY`); the job's spec
  names `ssh_agent`.
  A job that then does not start ends its forwarding at once (`not_started`).
  When the hub's answer
  says `session_vm_only` (the release asks for a confirmation per session), the keys go only into a work VM of scope
  `session` of the calling session; otherwise the call is `forbidden` with `ssh.SESSION_VM` before the relay starts
  (the device carries out the hub's answer, rule E-76).
- **Serving** (`workvm.sshagent.Forwarding`): each frame of the relay is one agent message of one connection, answered
  by that connection's `ssh.Agent` (identities, signatures, `session-bind@openssh.com` with session IDs of at most
  `ssh.MAX_SESSION_ID` = 128 bytes; every other request `FAILURE`).
  At most `sshagent.MAX_CHANNELS` (64) connections
  are open at once; a further one is closed at once without asking the hub.
  Each answer of the hub says how long its
  decision holds (`valid_seconds`, 5 s; without it the key is refused, `decision_missing`); before any message of a
  connection - a new one or an open one - is answered after that time, the device asks the hub again for each key (rule
  E-76): a refusal drops the key before it signs again, for the rest of the job, no key left ends the forwarding
  (`refused`), a hub out of reach closes that connection and holds: until the hub's `Retry-After` of a `429` or `5xx`
  has passed (`vaultuse.item.Unreachable`), else the transport backoff `sync.backoff.Backoff` (1 s doubling to 30 s,
  ADR-820 section 3.2), new connections and messages that need a fresh decision are closed without asking the hub; an
  answer that now says `session_vm_only` drops the key
  unless the job runs in a work VM of scope `session` of its session (`ssh.still_allowed`, code `session_vm`).
  At most
  `sshagent.MAX_PER_VM` (8) forwardings run in one VM; a further job with SSH keys is `unavailable` (`manager.SSH_FULL`)
  before the hub is asked.
  A key whose item
  names `hosts` signs only for an authentication request of a session bound, at every hop, to one of those host keys;
  a `hosts` field that names no host fails closed (the key is refused, `HOSTS_EMPTY`) - only an item without the field
  signs for any host.
  The device decides no host and no kind: it carries out the hub's answer and the owner's entries in the item.
- **The end**: the relay's stream ends by itself - `ended` when the job's state, asked from the VM
  (`WorkVms._job_over`, `workvm-job wait` without waiting), is final, `stopped` when the job still runs or the VM no
  longer answers (it went, its channel broke) -, or the device ends it (`not_started`; `stopped` at its
  shutdown, `workvm.shutdown.stop_ssh`), the hub refused every key (`refused`) or the relay broke its protocol
  (`broken`).
  Each end kills the process, drops every key from memory, writes `vault.ssh` per key through the outbox
  (job, scope, host entries, connections, signatures, refusals, result; never a key, a host or a command) and logs
  `runner.workvm ssh_agent_ended` with counts.
- **Rule E-62**: as in §12.3c - on a platform device the hub refuses the runner the item (`ssh.WORDS.central`); on a
  device of an organization (ADR-538 section 6) that device holds the key in its runner process while the job runs -
  the residual of ADR-101 section S1d.

### 12.3e The owner's Telegram account: `telegram.find`, `telegram.send` (ADR-904 stage S2b, decisions 8 and 13)

`agent_runner.vaultuse.executors` (`telegram_find`, `telegram_send`), `vaultuse.telegram` (the client),
`vaultuse.telegramform` (the forms, without the client library):
- **Which item**: `item` names a vault item of kind `telegram_account` (the app's `api_id`, `api_hash` and a signed-in
  MTProto session).
  **The hub decides** (rule E-76): the device asks the use route of §12.3b with the tool `telegram`
  and the operation (`operation_id`) - refusals as there (`rights_denied` with the reason's sentence, `not_found`,
  `hub_unreachable` retryable; `rate` is `limit_exceeded`); while the answer names `held_until` the device sends
  nothing and asks again after the hub's `retry_after_seconds` (1-60; `agent_hub.vault.hold.ASK_AGAIN_SECONDS`);
  an answer of the tool without `held_until`, or one that holds without a valid `retry_after_seconds`, is
  `upstream_error` with `decision_missing` (never a schedule of the device's own, ADR-820 §4; the one reading of a hold,
  `agent_runner.operations.hold.held`, shared with `mail.send`).
- **Where it runs**: the client code (`vaultuse.telegram`, with the library) is imported only when such an operation
  runs, so a device without the library loads every other executor; there the operation fails `upstream_error`
  (`executors.NO_LIBRARY`).
  The central executor installs the library with the package and runs these operations for
  every session on a platform device (rule E-62); the macOS package of an own device does not carry it, so an own
  device does not run them (a decision of stage S2b, not a gap: an account of the vault belongs at the central
  executor).
- **Every connection checked, no move**: every connection of the client, to any data centre, checks its address with
  the same public-address rule first (`vaultuse.telegram.CheckedConnection`, `rights_denied` otherwise); the client never
  moves to another data centre (`USER_MIGRATE` and the like end `upstream_error`, `MIGRATED`), so no address of
  Telegram's own configuration is reached, and each client keeps its configuration in a class of its own.
- **Before anything connects** (at the first answer, before a hold is waited for): the fields of the item - `api_id`
  decimal, `api_hash` 32 hex digits, the session decoded (version `1`, data centre, address, port, a key that is not
  all zero; `not_found` with the remedy otherwise) - and the session's address a public internet address
  (`address.public`, as a web request; `rights_denied` otherwise).
- **Mechanics**: Telethon (pinned, `pyproject.toml`), without updates, reconnects, own retries or flood sleeps
  (`vaultuse.telegram.CLIENT_OPTIONS`), 30 s for the connection and the requests; a chat is `me`, `@username` (resolved
  by Telegram) or an ID the newest 100 dialogs teach the client; a find answers at most 50 dialogs or messages (service
  messages left out, texts cut to 4096 UTF-16 code units, `truncated`); a send is one plain-text message without
  formatting or link preview.
- **Failures**: a signed-out or revoked session `rights_denied` (the owner signs in again with `agent-platform vault
  telegram --id`), a chat the account may not read or write `rights_denied`, an unknown chat `not_found`, Telegram's
  flood wait `limit_exceeded` (its seconds named), a text Telegram refuses `params_invalid`, any other refusal
  `upstream_error` with Telegram's error code; no connection `timeout` (retryable: nothing left the device, for a
  find also any end of the connection); a transport error code of Telegram or a failure of the protocol below its
  answers (`vaultuse.telegram.PROTOCOL_ERRORS`, Telethon's `InvalidBufferError`, `AuthKeyNotFound`, a bad checksum,
  message or type, `bad_msg_notification`) before the request left, and for a find: -404 `rights_denied` (the session's
  key unknown, sign in again if it stays), -429 `limit_exceeded`, any other `upstream_error` retryable; any other
  exception of the client before the request left `upstream_error` without a retry (`CLIENT_FAILED`); for a send, every
  end of the transport after the request left - a reset, a clean close (`EOFError`, `asyncio.IncompleteReadError`), a
  time that ran out - `timeout` without a retry ("it may have been sent"), every transport error code, protocol failure
  or other exception of the client that is no refusal of Telegram `upstream_error` without a retry (the same sentence),
  and Telegram's own failure (500, `-503`) `upstream_error` without a retry (it may have been carried out; before the
  request left, and for a find, it is retryable), and a `telegram.send` found `executing` after a restart ends
  `timeout` without a retry (`pipeline.INTERRUPTED_TEXTS`).
- **Audit**: the outbox item `audit` `vault.telegram` (target the item) with `{operation_id, scope, action, count,
  result}` for every outcome after the item was opened - never a chat, a name, a username, a phone number or a text.

### 12.3f `host.exec` and `host.file`: the owner's laptop bridge (ADR-904 section 4, stage S4a)

`agent_runner.hostbridge`, class `run`.
The owner's laptop bridge - a part of the task owner's agent tool on the
owner's own computer (`agent-platform host on`, 11-agent-access.md section 8.4) - carries the operation out, never this
device and never a VM.
The device decides nothing (rule E-76); the hub decides every use.
- **Checks**: the formal checks of `operations.checks` (step 1; `host.file` writes with `content` and reads without).
  No pre-check: whether the task may use the bridge is the hub's decision at the execution.
- **Execution** (`hostbridge.executors`): `POST /v1/device/host/request` `{operation_id, session_id, attempt,
  wait_seconds}`, the first ask with `params`: the whole parameters sealed under the workgroup key and signed by
  this device (kind `host.params`, `sealed_params`; `upstream_error` while the device holds no workgroup key),
  which the hub holds only in memory and hands to the bridge - the `operation.params` event holds only their
  stored form (owner decision of 2026-12-12); the bridge runs them only when their stored form is the event's. While the hub answers `pending` (it holds each request up to 20 s) the device
  asks again with the same body; how long the request lives is the hub's (30 s for the bridge to take it, or the
  session's `wait_seconds`; 900 s for its answer).
  `failed` is the operation's failure with the hub's code and sentence;
  `ok` carries the bridge's sealed answer.
- **The answer** (`hostbridge.answer`): an envelope in the event format of `04-crypto.md` section 4.3, kind
  `host.answer`, workgroup scope, the operation's organization, workgroup, task, session and the operation as `ref`.
  It is used only when its `lh` lies within the verified log, its author is - at `lh` and now - the task owner or an
  agent of the task owner (`OrgState.acting`), the signature verifies under that key, the ciphertext opens with the
  workgroup key of its epoch and the body is the result of the type's contract; anything else is `upstream_error`.
- **Nothing is retried**: a host operation runs at most once (a command run twice may do harm), so a hub that cannot be
  reached or refuses fails it (`hub_unreachable`, `upstream_error`) without `retryable`; the hub refuses a second
  attempt of an operation that has a request.
- **Content**: the `operation.result` event holds the stored form (sizes and SHA-256 of the output or the
  content, `operations.contentfree`); the session's answer the whole result.
  Until package P7 of ADR-538 this runner
  process sees the parameters and the result in plaintext, as it
  sees a work VM's jobs; ADR-904 decision 5 therefore admits the bridge only for sessions on an own device of the
  owner's private organization (the hub refuses every other device).
  Nothing of the parameters or the result is logged
  here; the hub audits `host.use` without content.
- **Stage S4b** adds `host.applescript` (an AppleScript the bridge runs with `osascript`; the result of `host.exec`)
  and `host.browser.navigate`, `.snapshot`, `.click`, `.type`, `.evaluate`, `.screenshot` (a tab of its own in the
  owner's Chrome; the result `result_host_browser`, the page after the action) on the same path: the same executor
  (`hostbridge.executors.TYPES`), the same hub decision and the same opening of the answer, which `answer.fits`
  checks against the type's result.

### 12.4 `cloudflare.pages_deploy` and `cloudflare.pages_rollback`: Cloudflare Pages (CFP-01, ADR-524)

`agent_runner.cfpages`, executed by the device; the token never reaches a session or a VM:
- **Whose token** (`cfpages.access` on `credentials.released.open_released`, the check `dfx.debug` uses too; pre-check
  and again at the execution): the task owner's `cloudflare_pages` record
  (device route `/v1/device/credentials/{owner}/cloudflare_pages`, cached like every record), for every turn of the owner's task
  whoever started it, as for `dfx.debug` (`rights_denied` while the owner is not known; ADR-636, KONZEPT E-72), the
  record verifies and opens (`not_found` naming `agent-platform credentials set-cloudflare-pages`, or a device that
  holds the `CK`), its **sealed** `use.wgs` names the session's workgroup and the owner has explicit `read`/`write`
  access there now, the project is on its sealed `projects` list and the token and account have their form
  (`rights_denied` naming the remedy); `hub_unreachable` when the record cannot be read.
- **Files** (deploy only, `cfpages.files`): `WorkVms.pack_into` packs `dir` and `functions` of the session's running
  VM with `workvm-job pack` into the device's scratch directory (`workvm_unavailable` without a running VM, `not_found`
  for a directory the helper cannot pack, `params_invalid` for one beyond the 512 MiB of `manager.SYNC_LIMIT` or the
  100 000 entries of `sync.MAX_ENTRIES` - the helper's exit code `jobs.PACK_TOO_LARGE` or a pack cut at the limit,
  `workvm_sync_too_large`; a helper of version 2 answers that with exit code 2, `not_found`, whose message names the
  limits); `workvm.sync.read_pack` checks the archive as for `workvm_sync from_vm`.
  Refused with `params_invalid` and the remedy: an entry the pack left out (link, `.git`, git-ignored, protected), an
  empty `dir`, `wrangler.toml|json|jsonc` or `.wrangler` anywhere, a `_worker.js` in `dir`, more than 20 000 assets or
  one above 25 MiB, a `_headers`/`_redirects`/`_routes.json` above 1 MiB, a `_routes.json` that is no JSON object,
  any file in `functions` but `_worker.bundle` (required; a multipart body with a `metadata` part),
  `functions-filepath-routing-config.json` and `_routes.json`, and a `digest` that differs.
  As wrangler, `_headers`,
  `_redirects`, `_routes.json` are fields, `.DS_Store`, `node_modules` (anywhere) and a top-level `functions` (each as a
  file or a directory, in exactly that spelling) are not deployed.
  Asset keys are BLAKE3 of base64 and extension (`cfpages.blake3`, plain Python), content types wrangler's table.
- **Requests** (`cfpages.client`, `https://api.cloudflare.com/client/v4`, 60 s each, no redirects): the project, the
  upload token (JWT), `check-missing`, `upload` (buckets of ≤ 1000 files and ≤ 25 MiB), `upsert-hashes`, the
  deployment as `multipart/form-data`, also without a file (manifest, branch, commit hash, commit message cut to 384
  bytes, `commit_dirty` false, the special files, `_worker.bundle`, the routing config, `_routes.json` of `dir` before
  the generated one), then the deployment every 2 s until its stage `deploy` succeeded or failed (at most 60 reads); rollback
  `POST …/deployments/{id}/rollback`.
- **Smoke test**: production at the first custom domain (else `<subdomain>`), a preview at its branch alias (else the
  deployment URL): `/` 2xx and the probe (`smoke_path`, else the first non-HTML asset of at most 5 MiB and with a path of
  at most 1024 characters, the `maxLength` of `smoke.probe`, Cloudflare did not hold before) with the deployed SHA-256,
  up to 12 tries 5 s apart, no credential.
  The site is the session's: a redirect is followed only to `https` on the
  same host and at most 3 times (else its status is the answer), a body is read up to 5 MiB (none of `/`), each try
  ends after 30 s. A failed smoke test is reported, not an error.
- **Failures**: `400` → `params_invalid` with Cloudflare's message; `404` of the project or upload token / of the
  rollback → `not_found`; `401`/`403` → `upstream_error` naming the token's permission, but at `check-missing`,
  `upload` and `upsert-hashes` (the upload JWT, renewed 30 s before its `exp` and once after a `401`/`403`) a second
  refusal → retryable `upstream_error` naming the upload token; `429`/`5xx`, no answer and a timeout →
  `upstream_error`/`timeout`, retryable only before the create (or rollback) request left the device or when its
  connection was never made - a lost answer to it may hide a deployment, so it says to check the deployments first,
  and a `429` was not carried out; a successful answer to that request without a readable deployment counts as lost,
  and an operation the pipeline finds `executing` after the runner stopped ends `timeout`, not retryable, with the same
  advice and no audit row (`pipeline.INTERRUPTED_ACTIONS`); after the deployment exists the message names it; a file
  that changed on the device during the upload → retryable `upstream_error`; a failed stage →
  `upstream_error` naming the production deployment that still serves; not finished after 120 s → `upstream_error`
  saying it may still go live, with the way back.
  Messages pass as printable ASCII with the token and the account ID
  replaced by `[hidden]` (`credentials.released.scrubbed`); the client replaces the upload JWT in its own refusals.
- **Audit**: the outbox item `audit` `cloudflare.pages` (target `credential`/the token's record) with
  `{operation_id, owner_id, kind, project, commit_hash, deployment_id, previous_deployment_id, digest, smoke, result}`
  after every attempt that passed the access check - never the token or the account (nor the branch: the audit chain
  takes no free text, the commit names the build).

### 12.5 Operations handed to the central executor (ADR-538 §4b, step P4)

The runner's part of the operation protocol of ADR-538 §4b; the formats are 04-crypto.md §4.15f and §4.15g, the endpoints 03-api.md §4.16a and §8.3.
It applies to a platform device only (devices of an organization: ADR-538 §6, D-538-1).
It is a target of step P4 and not built yet; until it is, §12 and §12.1 hold for every session.
The central executor's side is built in `agent_runner.central.operations` (part 3 of P4): it answers the pre-checks of `central.checks`, delivers a result and its git metadata answer sealed and signed with its own copies, posts a result whose post failed again from its copy, and serves `central.redeliveries` from them.
It answers every pre-check without a central pre-check of its type `rejected` with `upstream_error` and refuses what needs the archive channel.
Its execution is built in `agent_runner.central.execution` (part 6 of P4, ADR-538 §4b point 8): every operation of `central.operations` with the hand-over it ends once, visibly, with the result event and the transition `failed` in its own outbox.
The code is `params_lost` (retryable) without kept items of the operation's pre-check and `params_invalid` for a `boot_sig` that does not verify or items that do not belong to the operation.
It is `upstream_error` (retryable) for an upward transfer and for a type it does not execute yet, which is every type so far.
The reconcile step `central_operations` runs both, only while a valid central certificate names the installation; no executor is certified in production until a person has approved the activation of the container mode of the logins on the hub host (ADR-538 §7 step 5), so there it makes no call and writes nothing.
It keeps its copies, the items of its pre-checks and the operations it ended in its store (`runner.central_kept_copy`, `runner.central_kept_params`, `runner.central_ended`, 02-data-model.md §4), so a restart loses none of them and ends no operation twice.
A copy goes 30 minutes after the hub no longer lists its operation, the items 30 minutes after they came or with the end of their operation, a record of an end 30 minutes after it was written once the hub no longer lists the operation.
The note that a copy's post is no longer due changes only the copy that was posted (`version`): a newer result of the operation kept meanwhile stays due.

- **Which session.**
  The runner hands a session's credential operations over only while its guest reported a boot key (`runner.session.boot_key`) and runs the guest change `ADR-538-P4-transfer`, and only towards a hub with `limits.api` 6, which it then announces `central.handover` to.
  Every other session keeps the pipeline of §12 unchanged.
  No session is handed over before the archive channel to the central executor is built (D-538-6 of ADR-538 §9, decided as option (a); 03-api.md §4.16a).
- **The executor of an operation.**
  The runner chooses no executor (rule E-76): at an operation's request it asks the hub for the route (`POST /v1/device/central-checks/route`), which names one executor and its certification `seq`, or none.
  It checks that executor's central certificate and device key at `seq` against its own verified platform log and hands that one key to the guest with a guest control route of the guest change; the guest seals the operation's item and archive to it.
  A route naming none sends the operation down the pipeline of §12 without hand-over; a named executor that goes offline before its answer makes the pre-check `check_lost`, retryable, and a new attempt asks for a new route.
- **The workspace.**
  The runner takes no workspace export of a handed-over operation (step 3 of §12 takes one today for `github.commit` and `github.merge_base`).
  The guest takes the one snapshot or export at the operation's request and hands the runner its metadata: the number of files and bytes, the workspace digest of `merge_prep.digest` (paths, blob SHAs and modes) and the outcome of the secret scan with the patterns of step 3.
  The runner makes the checks of step 3 that need no credential on that metadata: the sizes, the secret patterns' outcome, and for `github.merge_base` the stored digest of `runner.workspace_state`, which it seals into the `gitstate` item.
  The content goes up in the chunked form of 04-crypto.md §4.15f with the pre-check request: the snapshot of a `github.commit` (`commit_snapshot`) and the listing of a `github.merge_base` export (`workspace_listing`, paths, blob SHAs and modes without content).
- **Pre-check.**
  Step 3 of §12 keeps every check that needs no credential.
  The checks that need one (the GitHub identity, the holds for a connection and for access, the facts of the registration) go to the central executor: the runner sends `POST /v1/device/central-checks` with the guest's `params` item and its own `gitstate` item, then reads the executor's answer (`kind` `check`) with `peek`, opens it with its device key and takes it.
  For `github.commit` the answer names the local tree SHA, the tracked artefacts and `no_changes`, for `github.merge_base` `workspace_dirty` or the pass, as the runner's own pre-check named them.
  It reads the answer when `central.transfers` of its desired state names it (the hint `reconcile` brings that at once); `peek` answers `pending` while the pre-check is open, which is no loss.
  It holds, rejects or registers by that answer exactly as by its own checks today; a lost answer (`check_lost`, `params_lost`, named so by the hub) fails the pre-check retryable, since nothing ran.
- **Registration.**
  Step 5 of §12 with `handover: true`, the session's boot key and its signature `boot_sig` (04-crypto.md §4.15f, label `handover-boot`, signed with the device key), without content; the dedupe tag from the dedupe fields of the pre-check answer (for `github.commit` the local tree SHA, as today).
- **Execution and result.**
  The runner executes nothing of a handed-over operation.
  For `github.checkout`, `github.merge_base` and `github.commit` the executor posts a git metadata answer and the result before the result event; for every other operation it posts no git metadata answer, and the runner expects none.
  When `central.transfers` names its result, the runner of such an operation first takes the git metadata answer (`kind` `gitstate`, sealed to its device key, never part of the stored form, since `merge_prep.markers` holds file lines; above 256 KiB in the chunked form over the archive channel) and holds it unapplied.
  Only then does it read the result (`kind` `result`) with `peek`, hand the sealed result to the guest, which opens it and answers the session, and take it.
  Once the guest has opened the result and imported its archive, the runner writes the held values - `runner.merge_prep`, `runner.workspace_state`, the base commit and the modes of a checkout - into its store, as it stores a preparation today only after the import.
  So a `gone` for the git metadata can come only while the result is still undelivered, and failing the operation `answer_lost` then stays consistent: the session never has a result whose git metadata the runner lacks.
  It takes no value of the relay or the archive channel whose executor's signature (`central-answer-sig`, `archive-channel`, 04-crypto.md §4.15f) does not verify against the executor's device key in its verified platform log; such a value counts as lost.
  A lost result (`result_lost` from the hub, also a seal the guest's current boot key cannot open) or a lost git metadata answer (`gitstate_lost`) is asked for again with `redeliver`, the session's current boot key and its `boot_sig`: the operation ran, so it is never failed as retryable, and the executor answers both again.
  The runner applies no time of its own (rule E-76): it fails the operation `answer_lost` only when the hub's `peek` answers `gone`, and the message says that it ran and that its effect is checked before it is asked again.
  When the git metadata answer or the result is `gone`, the runner drops the held values, hands no result to the guest, fails the operation `answer_lost` and also marks the repository's merge state in the session unknown, so a later `github.commit` with `merge: true` is refused until `github.merge_base` runs again; it never keeps a stale `runner.merge_prep` silently.
- **Archives.**
  The trees and bundles downwards and the commit snapshot and the workspace listing upwards take the chunked form of 04-crypto.md §4.15f; the runner carries the parts and opens none, over the archive channel to the central executor's TLS front (03-api.md §4.16a), signing each request with its device key.
  The channel's address comes from the hub as routing metadata (`channel` in the answer of the route and in `central.transfers`); the runner checks every answer of the channel against the named executor's signature, so a wrong address gains nothing.
  A result above 256 KiB that is no archive comes the same way (kind `result`, at most 64 MiB); the relay then holds only the seal to the boot key whose body names the chunked form (`{"result": {"large": …}, "type"}`) and the key item of its data key, both ciphertext.
  The executor gives a result's parts only to the device that registered the operation or to the device that asked for its re-delivery; after a move of the session, the new device asks with `redeliver` first and then fetches the parts.
- **Outcome reads and the branch keeper.**
  They are coordination and run on the hub by rule E-88 ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8 and P9; ADR-538 §4b points 6 and 7); this section gives the runner no part in them.
  The branch keeper left the runner with ADR-1316 P9a (#1965, decision D-4: the hub detects a conflict and orders its fix, the session makes every commit itself), so the runner carries no keeper export or import; until P8 is built, the runner reports outcomes as today.

The session device's side of the points above is built in `agent_runner.central.session` (part 4 of P4) and not wired yet, since nothing calls it.
It covers the route with the device's own check of the named executor at its `seq`, the hand-over of its key, the guest's `params` item with the runner's `gitstate` item and the pre-check answer.
It also gives the fields of a registration with `handover`, and delivers the git metadata answer and the result through the guest, with `redeliver` and `gone` as above.
Until the wiring follows (the registration at the hub, `central.transfers`, the guest's export with the checks of step 3 on its metadata, the writing of the held git metadata into the store), §12 holds for every session; a value in the chunked form waits for the archive channel.

## 13. Subagents (ADR-088, ADR-038)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the content of `subagent.*` - the purpose and prompt of a new child, each further instruction and the child's
> answer that becomes the result - is sealed between the parent's guest and the child's guest; the runner starts,
> resumes and ends the child and keeps the IDs, states and limits, and no longer builds or reads the prompt or the
> result.
> Until then this section describes today's state.

> Target of [ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): the hub ends a child once its job is done, nothing of a child is suspended or resumed, its conversation lies in an archive at the hub, and a further instruction starts a successor from that archive.
> This section changes with the pull requests of steps 2 to 7 and step 9 of ADR-5806 and describes today's state until each of them is merged.
> Step 4 is built with pull request #5835: the conversation of a child that ended lies in an archive at the hub (§6.6); nothing restores from it before step 5.

- Created only after hub acceptance of `subagent.request` (the limits depth and total are settings of the hub,
  ADR-088 §2, enforced in check H4; the runner pre-checks them with the values of the device state's `limits`).
  How
  many children run at once is no fixed number (ADR-075 addendum 2); an older hub's `subagent_max_running` is read
  past.
  A child is never refused because the VM of its task is full: it belongs to running work (HOT-32).
  It never
  starts on a VM without its reserve either (ADR-364 addendum 1): a new child prefers its parent's VM and starts on
  another VM of the workgroup when that one has no room (`reason=moved`); a suspended child, whose conversation exists
  only on its own VM, resumes there with room for itself and otherwise waits (`vm_full`, the instruction fails
  retryable).
  The room for children is kept when a new task is placed (§3.3.1).
- Placed by the same rules as every other session (ADR-075 addendum 9, §3.3): its parent's VM is its first
  preference; full, not measured, of an older size or of an older golden, the child gets another VM of the workgroup
  (running with room, restarted, or new).
  That is the choice within its
  parent's device; the device itself is the hub's (ADR-631 §7, always since ADR-1284): while the hub
  switch `child_anywhere` is off the decision of `placement._beside_parent` (`03-api.md` §4.6.2); a parent device a platform operator closed for new sessions (ADR-075 addendum 11) counts as offline among
  the scheduler's candidates and so has no room; a child in a task's dedicated VM (§3.10) or of a task that holds a dedicated Mac (ADR-325, ADR-631
  addendum 5) always stays with its parent.
  While the hub switch `child_anywhere` is on (`src/agent_hub/features.json`), the hub instead places the child on the first usable device with room in the one order of every candidate, the parent's device judged like any other (rule E-92, ADR-1774 gap V5).
  With none, no device is named: the child is accepted as a child on another device that waits (`child_elsewhere`, listed `requested`, with its `reason` to a runner of `subagent.retry`) until the hub places it on a device with room, its parent's like every other one to a runner of `subagent.beside` ("Beside its parent", below); an older runner starts only children it requested in that moment.
  The hub ends such a child `stopped` once its request ended, whether the switch is on or off, and while the switch is on with the reason `capacity_exhausted` once it waited 12 hours (`child_retry.OVERDUE`), well before this runner drops the request's parameters (`KEEP_PARAMS`, a day), so its parent's request fails.
  When the switch is turned off while such a child waits with its request still open, the hub's 15 s background job ends it `stopped` with the reason `capacity_exhausted` (at most 20 such children per pass, never inside a request): its parent's runner follows it as a child on another device, and with the switch off nothing else places it.
  Where it could never start (the parent's runner has not announced `capacity.move`, or no other active device of the workgroup did that the scheduler could take for the task and that runs the program the task is pinned to), the request is denied with `workvm_unavailable`.
  Where its task has as many sessions that have not ended as the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (default 20, a bound per task, ADR-088 section 2), it is denied with `limit_exceeded`, whose sentence names the setting `subagent_max_task_live` (`agent_runner.subagents.limits.denied_message`).
  It is denied the same way where as many first children of the sessions of the parent's device wait without a device as the hub setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` (default 100, at most 1000), whose sentence names `subagent_max_device_waiting`; each setting is named only when the hub sent it.
  Both reach the session in `get_context.limits` (to a guest with the change `E-92-V5-WAITING-LIMITS`) and in the harness line, apart from the other limits.
  A review subagent of its own program (ADR-1882) waits the same way for a device that runs that program; it gets its fallback model instead only where no other device of the workgroup could ever start it.
  The preference for the parent's device and the fallback to it while `child_anywhere` is off, and a child that stays with its parent, are today's state, open deviations of E-78 (sharpened 2026-12-22) that ML-17 of ADR-2020 ends, never a rule.
  A child placed on another device is reached through the hub (a child on another
  device, below).
  Its sandbox is new and its own on any VM (own Unix user and workspace; its instructions, results,
  pings and reads go through the runner - for a child on another device through the hub and the inbox, below), so
  nothing ties it to its parent's VM.
  New sandbox,
  `depth = parent.depth + 1`, `parent_session_id` set, same task.
  **Model access and model are the hub's**
  (KONZEPT E-73, ADR-818 §5 and §10; §10.1): the hub decides them in the transaction that registers the
  `subagent.request` and names them in the registration answer - `child_access`, the child's access order, and
  `child_model {model_id, required}`, the model that order was decided for (03-api.md §8.3) -, because the child
  starts before a device state lists it.
  That holds for a child on its parent's device.
  For a child that waits without a device the hub decides the access once it is placed (03-api.md §8.3).
  The parent's runner remembers neither the order nor the model of the answer for such a child; the child's device starts it from its own device state, which lists the child only once its order exists.
  The runner keeps both for the child on its own device (`model.orders.remember`) and starts
  it on exactly that access and model (`subagents.controller.child_desired`, `model.ordered`): it probes nothing,
  walks no kinds, and no entry of the parent stands in for the decision - the parent's recorded access only fills
  the preference field of the child's start.
  For a child of another agent program than the first one the answer also names `child_program {agent_program, program}` (03-api.md §8.3), which the runner keeps the same way until the device state lists the child (`model.orders.remember_program`, `sessions.desired.with_program`) and passes to the guest's start.
  The runner announces that with the feature `child.program`; the hub leaves such a child on its parent's device only then (ADR-1027 §6).
  The runner judges a given `model_id` by its form only (the formal check, `params_invalid`); whether the model may
  run the hub decides alone at the registration - outside the task's pin `params_invalid`, without a pin outside the
  catalog of every access kind `model_not_allowed` (check H4b, ADR-1882 amendments of 2026-12-21 and 2026-12-22,
  rule E-76); the runner sends it with the registration (`child_model`, only
  to a hub with `subscriptions.api >= 6`), the hub decides the access for it as a required model, and the runner
  starts the child on the model the answer names (`child_model`) as a required model: its own check refuses an
  ordered access whose catalog does not serve it (`access_refused` `model_not_served`) and never replaces the model.
  The answer's model wins over the request's: the hub may decide another one in its place (the base's model of
  Review 2 for a preferred one it cannot use, ADR-1882 amendment of 2026-12-23), and its order serves that one.
  An answer whose `child_model` names no model (`model_id` null) counts as well: the child starts on its program's default, in place of a requested model its provider retired (rule E-76, ADR-1027 amendment of 2026-12-29), and the start keeps that, so no later start goes back to the requested one.
  Only an answer without `child_model` (an older hub) leaves the requested model to count; when the answer of a hub that decides the model is forgotten, the model of the child's own entry counts before it.
  A child that names no model runs the model
  of the answer: the one of the task owner's setting for subagents as a required model (ADR-1032), else the task's as
  a required model (ADR-641 §2), else the model of the binding it takes over from its
  parent (ADR-791 §2), else the owner's default; when nothing of the answer is remembered any more (the device
  state lists the child already, or the daemon restarted) the model of the child's own entry
  (`controller.listed_model`), and only without either the model its parent runs, as a preference.
  The start then
  fails like every session's: without an order `access_order_missing`; with an order without an access the hub's
  reason (`model_access_unavailable`, `model_quota_exhausted` - a child never waits for a used-up access at its
  start); with an order the runner's check refuses, after the hub's next orders (§10.1), `model_access_unavailable`;
  and a platform start while the organization's daily budget is spent `budget_exceeded` (also the operation's
  pre-check for a parent on platform access).
  The operation itself succeeds once the start ran; a child whose start
  failed is `failed` with that reason.
  A resumed child that requested a model keeps the model its start took as a required model (HOT-31): the start
  keeps it with the child's first instruction (`subagents.instructions.requested_model`), so a resume, a stalled start
  set up again and a new order of its gateway never go back to a requested model the hub replaced; a child placed
  here takes the model its entry lists, the hub's decision, over its request's (`remote.decided_model`), also one that
  is not required or none, the program's default, in place of a model its provider retired meanwhile.
  One without a requested model takes the model of its entry (the task's as a required model, or the model of its
  binding).
  Initial prompt = `"Purpose: <purpose>\n\n<prompt>"` (prompt ID = the
  operation ID: the child's first instruction); harness adds "You are a subagent session of session <parent> for task
  <task>; answer each instruction of your main agent with your last message of that turn; you keep running and
  receive further instructions until your main agent stops you; you may request further subagents only via
  `subagent.request`".
  A guest with the change `HARNESS-CORE` gets no such line: its rules and its block `## Session` say the same.
- **Turns.**
  A child keeps running after a turn: when a turn ends (`idle`), the last assistant message (≤ 64 KiB)
  is the result of that instruction and the parent gets the ping `subagent.finished` (per turn, ping ID stable per
  child and instruction, `ref` = the child; only for a parent that has not ended), which wakes an idle main session
  (§9 "Wake").
  A turn that ends with
  `StopFailure` fails the child `agent_exited` - except a retryable model error (`rate_limit`, `overloaded`,
  `server_error`, and a refused login, `authentication_failed`, as often as the hub orders it): that turn stays the instruction's turn and the platform continues it (§ "Model rate limit"), and
  only when it gives up does the child fail.
  Until then the parent's next instruction waits as behind any running
  turn and the result answers `idle` with the cause; `subagent.stop` ends the wait.
  A child that waits so is suspended once its unit has run 7 of its 8 hours, unless the next try is due within 2 minutes or a person's terminal is on its pane, and it is resumed in a new unit when the try is due (`Turns.rest_waiting`, `model.retry`, ADR-4686).
  It is resumed only while its access order names an access and does not wait.
  An instruction to a suspended child whose order waits and names no access waits as well, because the resume would end the child.
  The result of such a child answers `idle` with the missing or used-up access as its cause and the beginning of the wait (`cause.since` of the order); while no access exists the runner reports no time of a next try (`model.retry.align`).
  An idle child is suspended after the hub's decision `idle.session_s` (ADR-820)
  like a main session (never while an instruction waits, never while a person's terminal is on its pane, its idle time
  counting from when the last one left) and resumed with its conversation by the next instruction or by a person's
  window (section 11.3b; a child woken so is `idle` once its agent is ready and is suspended again the same way).
  A
  turn a person types into its pane is no instruction's turn: the result of an instruction is the last message of its
  own transcript turn (the newest of the child's messages with a `turn` at or above the instruction's `turn_floor`,
  the turn its acceptance counted: one above the higher of the child's newest message turn and its last prompt's
  turn, `prompt_turn`, and below its `turn_ceiling`, the turn counted for the next prompt the child accepted; without
  one, the child's newest message when that prompt was accepted, `ceiling_message`, since the guest counts the turns
  of one agent start only; runner migration `0075_subagent_result_message`), kept as
  `result_message` once its end is handled, and the parent's ping for it does not wait for a typed turn that
  followed at once.
- **Instructions.**
  `subagent.instruct {session_id, prompt}` gives a child of the requesting session its next
  instruction (runner pre-check: a child of this session in the same task that has not ended, else `not_found`; a
  suspended child is resumed on its own VM when that VM has room for it, else the instruction fails retryable
  `upstream_error` until there is room, §3.3.1).
  Instructions of one child (`runner.subagent_instruction`, the request first) are handed over one at a time in the
  order of their creation, one per turn: the next waits until the child accepted the previous one and that turn
  ended.
  The executor resumes a suspended child, registers the prompt at the guest with the child's sender line
  (prompt ID = operation ID) and succeeds with `{session_id, instruction_id}`.
  The acting user of a child's turn is
  the acting user of the instruction it accepted (`credentials.acting.stamp`; before its first acceptance the one of
  the `subagent.request`; nobody for an instruction from a typed turn, `subagents.turns.passed_on`): it decides only
  its operations' `triggered_by` - the child's reads and connections follow from its task (KONZEPT E-72, ADR-636).
  This hand-over is local; to a child on another device (below) the parent's device routes the instruction through
  the hub instead (outbox item `child_prompt`, step `routed`), the child's device hands it over one per turn and
  answers step `accepted` (or step `refused` with a code when it can never hand it over), and the executor succeeds
  once the hub lists it accepted, or fails with that code once the hub lists it refused.
- **End.**
  `subagent.stop {session_id}` (same pre-check) stops the child; it also ends when its parent ended
  (stopped by the runner of the parent's device; a child on another device ends when the hub lists it `stopping`,
  which it does when the parent ends or for a routed stop), when the task is closed, when `subagent_max_runtime_seconds` (> 0) is reached since its
  creation (`failed` `runtime_exceeded`), and when its VM moves to the newest golden or is replaced by hand while the
  child is `suspended` and its parent rests (§3.6 step 0, ADR-093 addendum PR-540).
  The end pings the parent
  with the ID of the newest instruction.
- **Result.**
  `get_subagent_result {session_id, wait_seconds?}` answers the newest instruction: `working` (or a start
  state) with `instruction_id` while it waits or its turn runs; `idle`/`suspended` with `final_text`, `finished_at`
  and `instruction_id` once that turn ended; `stopped` with the last turn's `final_text`; `failed`.
  A child that waits after a refused turn or for an access is `idle` with `cause` and without `final_text`; a child on another device for which nothing names a wait or work is `unknown` (ADR-4686).
  `wait_seconds`
  (≤ 30) waits for the end of that turn or of the child.
  The text is read from the outbox (ADR-038); for a child on
  another device from its session.output events and its turn marks in the inbox (below), a few seconds later.
- **Older guests.**
  A child whose VM runs a guest before ADR-088 (golden guest version < 0.3.0) keeps the one-shot
  end of ADR-038 (stopped after its first turn, one ping per child), its former harness line and the former answers of
  `get_subagent_result`.
- Full session in every respect: own events, terminal, hooks, audit, metrics; visible in the web as a child (at any
  depth).
- **A child on another device** (ADR-631 §7; always since ADR-1284): the hub may place the child on another device with room (the registration answers `child_elsewhere`).
  The parent's device keeps
  it as `runner.remote_child`, not as a session row, so nothing of the above reaches it there
  (`subagents/remote.py`): the request succeeds with `{session_id}` once the hub lists the child started, and fails
  (`upstream_error`, naming `agent_start_failed`) when it is listed `failed` or ended - the child's device fails a
  placed child whose request event it cannot take with `agent_start_failed`, which also ends its booking at the hub:
  `PARAMS_WAIT_S` (600 s) after a pull since it first saw the child drained the workgroup's inbox scope (no `more`, not
  blocked), or at the latest `PARAMS_CEILING_S` (3600 s) after it first saw the child when that scope never drains
  (a failed child the hub lists with `setting_failure` fails the request with the sentence that names the task
  owner's setting for subagents instead, ADR-1032 §3, `model.orders.listed_setting_failure`);
  `subagent.instruct` and `subagent.stop` pass the same pre-check against the child's state at the hub
  (`remote_children`) and are routed through the hub (outbox item `child_prompt`, step `routed`); an instruction
  succeeds once the hub lists it accepted by the child's device (`remote_children[].accepted`) and fails with the
  listed code once the hub lists it refused by a step `refused` of that device (`remote_children[].refused`), a stop
  succeeds once the hub lists the child `stopping` or ended.
  The child's `session.output` events and its turn marks
  come through the inbox: the child's device marks the start of each instruction's turn with a `session.status` event
  (`working`, reason `instruction_accepted`, its `instruction_id`) and, where it ends that turn itself (the end of a
  turn the platform does not continue, or a continuation given up), its end (`idle`, reason `instruction_ended`, its
  `instruction_id` and the `turn_ceiling` of a prompt accepted during the turn); the end mark above the start mark in
  the child's event order ends that instruction's turn.
  A `Stop` or `StopFailure` of the child ends nothing on the
  parent's device: a turn a retryable model error ended stays the instruction's turn while the child's device continues
  it (`model.retry`), so the parent gets no ping until the continued turn
  ended, and its result is the continued answer, as for a local child; a turn's outputs at or above its
  `turn_ceiling` are none of its result.
  While the hub lists such a child `idle` or `suspended` with a `wait` (`remote_children[].wait`), `get_subagent_result` answers `idle` with the cause and the beginning.
  Without a `wait` it answers `unknown`, never `working` (`retries.rests_elsewhere`, ADR-4686).
  The turn is closed, the parent pinged and `get_subagent_result` answered as
  above only once that end settled, since the outputs of the turn's last message may follow its end: `SETTLE_S` (2 s) after the parent's device first saw the end and a pull
  begun after that moment drained the workgroup's inbox scope, at the latest `SETTLE_MAX_S` (30 s) after the first
  sight (the bounds of a local child's end); until then the turn counts as running.
  The end of the child - the hub
  lists it `stopped` or `failed`, or no longer lists it (then `stopped`) - settles the same way, after which
  `get_subagent_result` answers `stopped` with the last message of its last turn and the parent is pinged once, with
  the ping ID of its newest instruction (a `failed` child has no final text and needs no settling); until then it
  answers `stopping`.
  A restarted parent's device pings such an end of the last hour again once it settled, with the
  same ping ID, as for a local child, and pings again each turn of a live remote child that ended within the last hour
  (a turn is closed before its ping, so a daemon that stopped between the two sent none).
  The child's device starts a child listed with `parent_elsewhere` from its listed
  request: for a request that named a `model_id`, the model the hub decided for it (`subagents.remote.decided_model`) -
  towards a hub that decides the model access (`subscriptions.api` 6) what its entry lists: a required model
  (`session.requested_model`: the request's, or the one the hub put in its place, ADR-1882 amendment of 2026-12-23),
  for which a listed `binding`, also one to that model, is dropped, as a
  local child with a model of its own takes none, `prompts.resume.requested`, and the hub binds the child to that
  model's family with its first order, ADR-818 §11; or a model that is not required, or none (the program's default),
  in place of one its provider retired while the child waited for a device; only towards an older hub the request's
  own, required -, else the task's model
  (its entry's `model_id_pref` with `model_required`), else its parent's binding (ADR-791 §2), which the hub lists as
  its `binding` (the parent's own, else that of the session the parent continues), with the model the parent's device
  reported for the parent as its `model_id_pref` (`agent_hub.sessions.device_state`) - the hub binds a local child
  to its parent's binding with its first order (ADR-818 §11); it keeps the model it started a requesting child on
  with the child's first instruction (`runner.subagent_instruction.requested_model`: that device has
  no operation row of the request), so the resumed child keeps that model and its model family's week counts
  (HOT-31, ADR-641 §6) as a local child's, and hands over its listed instructions one per turn with the parent's sender line, each read from the parent's
  `operation.params` and answered with step `accepted`; an instruction it can never hand over - the hand-over fails for
  good, for example the child ended (`not_found`) or its guest refused the prompt (`upstream_error`), or its
  `operation.params` are not on that device within the bounds of a missing request above (`timeout`) - it answers once
  with step `refused` and that code (the first answer counts) and goes on with the next one; a retryable failure is
  tried again at the next reconcile.
  A kept `operation.params` event is dropped a day after it arrived (the window of a
  received prompt event, §2.3), never while the hub lists its instruction; the parent's device drops the kept events of
  a remote child an hour after the child ended (as long as the window of a local child's final text, §2.3, which counts from the outbox items of its turn instead; until then the text stays readable, also while the child lives) and keeps its row, so `get_subagent_result` answers its final state for good (then with an empty `final_text`).
  From its
  start on it is a child like any other there.
  It ends with its parent: the hub lists it `stopping` when the parent
  ends.
  It also ends before its outdated VM moves, once the hub lists it with `parent_rests` (§3.6 step 0).
  All of this only while the device state carries `capacity_move` (`remote.moving`): to another hub the runner
  sends no item `child_prompt` and no `jobs` (an instruction or stop of a remote child then fails `upstream_error`),
  starts no child listed with `parent_elsewhere` and keeps no `operation.params` of other devices.
- **Jobs over a restart** (ADR-093 addendum PR-5608, `WorkVms.older_job`): after a restart of the daemon the child's device asks the work VMs of the child, of the sessions below it there and of their task for jobs of the daemon before.
  It sends no `jobs` until they answered, counts an unreadable answer and a job list that may leave a running job out as a running job, and asks again every 5 s until none runs.
  A work VM that runs no more is forgotten within the same 5 s, also while no child asks for it, and the questions under way end with the daemon task `subagents`.
- **Beside its parent** (ADR-2928, gap V5 (a) of ADR-1774, `subagents.remote.BESIDE`): the runner announces `subagent.beside`.
  The hub may then place a child that waited since its registration, or an attempt, on the parent's own device; `sessions` lists it with `child_prompts` and without `parent_elsewhere`.
  The runner starts it from the parameters of the request it already holds, exactly as a child its session requested here, and follows it as a local child from then on: its turn marks, its pings and `get_subagent_result` are those of a local one, and an instruction or a stop that waited for it is handed over here.
  Until it is listed there it is followed through `remote_children` like a child on any other device.
- **A child refused for capacity** (the owner's order of 2026-12-15, `subagents/retries.py`, contracts/changes/SUBAGENT-RETRY.md): the runner announces `subagent.retry`.
  A child a device fails `capacity_exhausted` before it ever started gets a next attempt from the hub on another device (`agent_hub.sessions.child_retry`), with the request as its first instruction; so does one whose start the hub ended `stalled` before it worked (ADR-2928).
  Its parent's device takes the attempt like every other one once its runner announced `subagent.beside`.
  The parent's device records the attempt `remote_children` lists with `retry_of` and `operation_id` as a remote child, and `get_subagent_result`, `subagent.instruct` and `subagent.stop` with the first child's ID act on the newest attempt.
  The hub decides in the refusal's transaction whether an attempt follows - only while another active device of the workgroup announced `subagent.retry`, or the parent's device `subagent.beside` - and lists its decision in `refused_children` (the refused child with `attempt_id`, or without one); the device keeps no clock of its own.
  The hub lists the decision as long as the parent has not ended, also to a device that reads its state only much later; the device keeps it with the session once first seen (`runner.session.retry_decided`), so it still counts after a restart and after the parent's end.
  A refused local child the hub has not listed yet is answered `requested` and its end is not pinged; listed with an attempt its own end is never pinged, listed without one its end counts as before and the answer says that no other device can take it.
  The answer of a failed child and of a child that waits for capacity carries `reason` (`{code, detail?}`, e.g. `capacity_exhausted`, `disk`) and `cause` for a guest with the change `SUBAGENT-RETRY`; an older guest gets its answer as before.
  The `cause` of a child whose attempt is listed says that the platform tries it again on another device; that of a child the hub has not decided about yet says only that the hub has not decided yet whether another device takes it.
  The failure reason and the refused resource are kept with the session (`runner.session.failure_reason`, `failure_detail`).
  As the attempt's device the runner takes an instruction that names the first child (`sessions[].retry_of`).

### 13.1 Rights profiles (KOR-51, ADR-094 §3)

A session may carry a rights profile `{name, operations, reads}`; without one it may do what its human may (A1,
E-11).
The runner keeps the section `agent_profiles` of the desired state (`profile_state`, reconcile step 46
`agent_profiles`; a desired state without it clears it) and, for a child the hub accepted with a profile of its own,
the answered `child_profile` (`session_profile`) until the next state lists the child; a child the state does not
list yet has its parent's profile.
It enforces the effective profile three times:

- **Operations:** right after the formal checks of every request (`profiles.check.operation`): a type outside the
  profile is rejected locally with `rights_denied` and a sentence that names the profile and who can change it (a
  person for a main session, the parent for a child).
  `subagent.request` with `profile` needs a name known in the
  workgroup that allows nothing beyond the session's own profile; the name is registered as `child_profile`.
  A
  session whose effective profile the hub marked `children_at_hub` (the built-in `task_orchestrator` of the main
  session of a task handled by an orchestrator session,
  [ADR-1012](../adr/1012-task-handling-to-do-session-or-orchestrator.md) §2) needs only a known name: the hub checks
  the child's profile against the ceiling without the computed profile and answers the child's own effective profile
  as `child_profile`, which the runner keeps for the child instead of its parent's. The runner decides this by the
  field, never by the profile's name (rule E-76).
  The hub also marks every profile that may open or change a pull request, so such a session's `review` child reaches the hub's check (ADR-094 §1).
- **Work VM and browser tools** (`workvm.call`): a tool whose type or right the profile does not allow is answered with
  the tool error `forbidden` before anything starts - by the contract's `tools` map (`contracts/ops/classes.json`):
  `workvm.request` for the work VM tools, `browser.open` for the browser tools that open and read a page, the right
  `browser.input` (ADR-912) for those that act in a page (click, hover, type, select, press, evaluate, upload,
  download, dialog), `mac.request` for a work VM tool with `target: "mac"`.
- **Reads** (`platform.query`): reach `workgroup` reads no other workgroup and not the organization's member list,
  reach `task` in addition no other task, no task list and no workgroup or organization whiteboard (`forbidden`).

Every session start carries the profile in `POST /v1/sessions` (`profile`, guests 0.4.0 and later: the guest does
not offer the excluded tools and records an excluded operation as locally rejected) and one harness line naming the
profile.
The guest offers no file tool that writes (`Write`, `Edit`, `NotebookEdit`) to a session with the profile
`orchestrator` or with a profile whose `withheld_tools` names one of them, and gives a main session whose profile
carries `brief: "orchestrator_session"` the rules of the role `orchestrator` (§8, ADR-1012 §2).
What a device applies beyond the types is the hub's decision (rule E-76): to a runner that announced `profile.tools`
a profile of the section `agent_profiles` and of `child_profile` carries `withheld_tools`, `brief` and
`children_at_hub` where the hub set them (`contracts/common.json#/$defs/device_agent_profile`; for the computed
`task_orchestrator` all three, for a profile that may open or change a pull request `children_at_hub` alone).
The runner keeps them with the profile and sends `withheld_tools` and `brief` with `POST /v1/sessions` only to a
guest with the change `ADR-1012-tools` (or a new VM); an older guest gets the profile without them and decides as its
golden was built.
Merges (`github.merge`), verdicts (`review.verdict`) and the workgroup's merge criteria and separation of
duties are §12.1 and 03-api.md §9.

**Process analysis** (KOR-53, [ADR-097](../adr/097-process-analysis.md)): the read tools `get_usage`, `list_audit`,
`list_workgroup_operations` and `get_metrics` (03-api.md §8.1) are answered like `list_tasks`: the arguments are
checked again, the workgroup (`workgroup_id`, default the session's) must be readable by the read scope (the own
workgroup only, within the profile's reach; ADR-636), then the runner asks the hub's device route of that
workgroup (03-api.md §6.1) and keeps only rows of the session's organization and that workgroup in the contract's
form; an audit row's `detail` keeps only flat tokens and an untokenised `target_id` becomes null.
Every call is a
`platform.read` event and a `read.session.<tool>` audit item with `read_wg_id` and `triggered_by` (the hub counts
identical reads within one hour, refused ones within 300 s, in one `audit.repeat` row instead of a row each, ADR-063 §3).
The runner announces
`platform.analysis` (`Agent-Features`), which the hub requires for analysis tasks.
A session with the profile
`analysis` is restricted like any other profile; its main session reads the rules of the role `analysis` (§8).

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the central executor answers every platform read tool of a session on a platform device - these four and
> `list_tasks`, `get_task`, `get_task_messages`, `get_whiteboard` and the others -, checks the rows and seals the
> answer under the session key; the runner carries the request and the answer.

## 14. Metrics

Sampling every 15 s by the `metrics` task (sources and sinks in `08-monitoring.md`): host values, `limactl list
--json`, VZ process values, guest `/v1/metrics`.
Outbox `metrics` items and, if configured, the textfile.

## 15. Claude Code updates

Version pinned in `images/versions.json` (`claude_code`, tarball sha256).
An update is a PR that changes the pin
and MUST pass the gate of `runbooks/claude-code-upgrade-gate.md`, among it the model-double E2E (`07-testing.md`) on a
golden built with the new version, and a check that no new routes/headers are
unknown to the model double (double fails on unknown routes).
The attack suite is not required (ADR-008, amendment of 2026-12-22).
Then `agent-runner image build`; running VMs move
per §3.5.

## 16. Own device: installation without a terminal

Decision: ADR-074 (KOR-59).

An own Mac becomes an org device through one signed, versioned package (`agent_runner/install/`):

- Part: Build
  - Module: `install/build.py`, `scripts/macos-package/`
  - What it does: From one commit and the lock (`lock.json`, `requirements.lock`, every input pinned by SHA-256): relocatable CPython 3.12 with the runner's dependencies (`pip --require-hashes`) and `agent_runner`/`agent_cli`, Lima (without its agents for macOS guests), PostgreSQL, the golden's sources, the launchers;
    modes and times normalised, byte code with unchecked hashes, each file compiled by a fresh interpreter that reads no byte code (so it does not depend on what a compiling process compiled before);
    optional code signing (hardened runtime, entitlements) **before** the manifest, refused with `build_failed` `sign_missing` (each `sign_missing path=…` on standard error) when a Mach-O file lies inside an archive;
    `release.json` + signature (with the `fetch` entries the installation downloads itself: `claude-code` and Codex's builds `codex-<system>-<arch>` of the lock's `codex`,
    whose version must be the golden's pin, else `build_failed` `codex_pin`); `pkgbuild`; `latest.json` + signature with an expiry (≤ 120 days).
    Two unsigned builds of one commit give the same `release.json` (a signed build is compared on its unsigned stage).
- Part: Release
  - Module: `install/release.py`
  - What it does: Canonical JSON, Ed25519 signatures of the release key; only keys of `install/release_keys.py` (public data) are accepted; version `YYYY.MM.DD.HHMM` of the commit time.
- Part: Checks
  - Module: `install/preflight.py`
  - What it does: macOS ≥ 14, Apple silicon, `kern.hv_support`, memory ≥ 16 GiB, free space ≥ 50 GiB; no memory reserve is written: an own device uses the host reserve of every device (§1.3.1).
- Part: Owner
  - Module: `install/owner.py`
  - What it does: The runner runs as the Mac's owner (UID ≥ 501): the agent way names the owner of the request file, Installer.app the user at the screen, an update keeps the recorded one.
    No account is created (macOS 27 refuses to delete one again, ADR-074 §3).
- Part: Root helper
  - Module: `install/root.py`
  - What it does: `postinstall` (check the payload against its manifest, `current`, keep one previous version,
    Claude Code and Codex's pinned build of the Mac's architecture for the host (`install/hosttools.py`, §10.2b), maintenance daemon, runner home created by the owner, enrollment from the spool with the code on `enroll --code-file -`'s standard input, runner daemon, `state.json`), `uninstall` (runner's `uninstall` as the owner,
    its home and the parents the installation created, plists, receipt, payload; prints `leftovers`), `leftovers`, `maintain`.
- Part: Daemons
  - Module: `install/daemons.py`
  - What it does: `swiss.dfx.agent-runner` (the owner, settings below) and `swiss.dfx.agent-runner.maintenance` (root, every 15 min), both through `libexec/dfx-agent-runner` (`python -I -B -m …`).
- Part: Updates
  - Module: `install/update.py`
  - What it does: Feed read at most hourly, verified with the installed version's keys; installed when no session works, inside 02:00–05:00 or after 7 days of waiting; store kept as an APFS clone; kept only when the runner reports a new hub connection within 10 min, else the way back; two failures mark a version bad.
- Part: Agent way
  - Module: `install/admin.py`, `agent_platform/ownmac.py`
  - What it does: One `osascript … with administrator privileges` with a constant root script (package copied, digest checked on the copy, request and owner moved into the spool, `installer`).

Settings of an own device's runner (plist `EnvironmentVariables`): `AGENT_RUNNER_HOME=~/.local/share/dfx-agent-runner`,
`HOME=<the owner's home>` (so `limactl` run with exactly this environment finds `~/.lima`), the
manifest's `HUB_URL` and `PLATFORM_ROOT_KEY`, no `MEMORY_RESERVE_MIB` (§1.3.1) and no pool setting (the warm pool is 1
like on every device, §3.2), `GOLDEN_TEMPLATE` of the
payload, `LOGIN_AUTOMATION=off`, `VM_PREFIX=dfx-` (`TEST_MODE=1` only for a test build whose hub is loopback HTTP).
No `GUEST_OPERATOR_ROOT`: an own device is an org device, so the hub's `guest_operator_root` is false for it (§1.3,
ADR-465 addendum); the package offers no way to change a setting, and an update writes the plist again.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §6 and §9 (rule [E-62](../KONZEPT.md#e-62)): an own
> device is a device of an organization and the recorded exception of ADR-538 §6 until open decision D-538-1 is taken;
> with that decision the root helper no longer installs Claude Code for the host, the signed manifest no longer
> carries the `claude-code` entry and the update removes the copy installed before.
> This section describes the state
> built today.

A verified `remove` of the device in every org whose log it holds is persisted as `device_removed` (§2.2 step 4,
`assignments/teardown.py`; `status` prints `removed`); the maintenance daemon then removes the installation by itself.
A `key_revoked` refusal of the hub alone never does.

Paths: payload `/Library/Application Support/DFXAgentRunner/` (`versions/<v>/`, `current`, `host/`, `spool/` 0700,
`downloads/` 0700, `log/`, `state.json` 0644, `maintenance.json` 0600), plists in `/Library/LaunchDaemons/`, receipt
`swiss.dfx.agent-runner`.
Release operation: `runbooks/own-device-release.md`.


## 17. The main orchestrator as a platform session

Decision: ADR-082 §6 and §9.6–§9.9 (KOR-57).
The user's main orchestrator (its agent with its own identity) may run
inside a running **main** session of a task in the user's **private** organization on a **platform** device.
The
hub owns the request, the binding of the session to its device and task owner and the revocation at the session's
end (`03-api.md` §4 and §6); this section is the runner's, the guest's and the agent tool's part.

### 17.1 Flow

1. The hub hints the runner (`session.orchestrator`, content-free); the hint wakes the reconcile run (§2.2), and
   `GET /v1/device/state` lists the work as `orchestrators:[{session_id, step:"keys"|"handover"|"revoked"|"restore",
   pairing_id}]` (`keys` only while the session has no live pairing at the hub: every such item gets fresh keys from
   the guest; `revoked` with a pairing of this device the hub revoked, of its newest 200 those whose session runs or
   has ended, first in the list, and a running session's newest pairing also behind 200 newer ones: while the session
   runs the runner ends its row, so the relay stops, deletes the state
   it keeps of it (§17.7) and asks the guest to end the orchestrator, `POST /v1/sessions/{id}/orchestrator/end`; the
   row and the state of an ended session it deletes at once; while the session is paused or its VM does not run it
   changes nothing, since the guest has to be told; a pairing without a row here is left out (`work.due`);
   `restore` with
   the active pairing whose claim this device reported `missing` while it keeps the orchestrator's state (outbox item
   `orchestrator_claim`): the runner puts the kept state into the session's VM, carried out by `moves.restore_ordered`,
   see §17.7).
   The reconcile step `orchestrator` takes each session that runs here, is a main session (`depth` 0) that has not
   ended, whose organization is private in the verified log and whose device is a platform device; anything else is
   skipped with a log line.
2. Keys: the runner asks the guest (`POST /v1/sessions/{id}/orchestrator/keys`, §17.3) with the hub's origin, its
   pinned response key and the platform root key.
   The guest runs `agent-platform pair --session` under the system
   account `agent-orch` (§17.4); the tool draws the key pair in its state directory and returns
   `{pairing_id, pub:{kem,sig}, pop, fp}`.
   The private keys never leave the VM.
   The hub key goes in with the ID
   `pinned` (the device pins the key itself, `device.json`); the session's VM must run.
   The runner checks the answer
   (exactly these fields, `fp` the fingerprint of `pub`, `pop` the proof of possession for `pairing_id`) before it
   signs anything (`keys_invalid` otherwise).
   A session whose pairing was handed over is not asked again.
3. Registration: `POST /v1/device/orchestrator-pairings`
   `{session_id, pairing_id, pub, pop, fp, device_sig}` (signed by the device) with
   `device_sig = b64u(Ed25519_device(P‖"orchestrator-key\0"‖canonical({"fp","pairing_id","session"})))`, `P` =
   `agent.dfx.swiss/v1/`.
   The hub answers `{pairing_id, expires_at}`.
   The runner stores the pairing
   (`runner.orchestrator`, `registered`).
   A registration whose outcome nobody can tell (a timeout, a lost or unsigned
   answer, as at a restart of the hub: `HubTransportError`) stores it all the same (`register_unknown`): the hub may
   hold the pairing, and without the row step 4 refused its handover (`not_ours`), the pairing expired unclaimed and
   every Telegram text to the orchestrator waited for it (production 2026-12-11).
   Should the hub not hold it, it still
   lists `keys`, and the next registration replaces the row; a refusal of the hub (`HubRefusal`, nothing stored)
   stores nothing.
4. The user approves in the browser (the hub's and the web's part) and the browser stores the handover; the work list
   then names the session with `step` `handover`.
   The runner fetches `GET /v1/device/sessions/{id}/orchestrator` →
   `{session_id, user_id, requested_at, requested, pairing:{pairing_id, state, expires_at, handover:{ct, sig}|null}}`.
   It accepts the handover only when `session_id` and `pairing_id` are its own row, `user_id` is the session's task
   owner, the task owner is an active user of the session's organization in the runner's **verified** log and `sig`
   verifies under that user's signing key over `P‖"orchestrator-handover\0"‖canonical({"ct","pairing","session"})`.
   Anything else is refused (log line `handover_refused`, the pairing stays `registered`).
   A hub therefore cannot hand
   the session an account of its choosing.
5. The runner passes `{pairing_id, ct, user_id, user_pub:{kem,sig}}` (the keys from the verified log) unopened to the
   guest (`POST /v1/sessions/{id}/orchestrator/handover`) and marks the pairing `handed_over`.
   The guest has the
   tool claim (`agent-platform pair --session --handover`): the tool opens `ct` (remote handover format of ADR-067),
   claims through the relay, checks the anchor against `user_pub` and `GET /v1/me` and stores its state.
   Then the
   guest starts the tool's MCP server (`agent-platform mcp --socket /run/agent-orch/mcp.sock`) and restarts the
   session's agent with `--resume` and the second MCP configuration (§17.5) once the session is `idle`.

### 17.2 Hub relay

The tool has no network: it signs every hub request itself (`agent-request-v1`, key ID `agent.<32 hex>`) and hands
`{method, target, headers, body}` to the guest control process over `/run/agent-guest/orch.sock` (§17.4).
The control
process journals it as the pending call `relay` (journal kind `hub.relay {pending_id, method, target, headers,
body}`, `body` b64u) of the orchestrator session and waits for the answer (`RELAY_WAIT_SECONDS`, 40 s).
The runner
(`orchestrator/journal.py`) forwards the bytes unchanged to **its own hub origin** – only for a session that has an
orchestrator pairing (`registered` or `handed_over`) and has not ended, only with the methods `GET`, `POST`, `PUT`,
`PATCH`, `DELETE`, a target under `/v1/` without `..` segments, the headers `Agent-Key` (an `agent.` key ID),
`Agent-Time`, `Agent-Nonce`, `Agent-Signature`, `Content-Type` and a body of at most `RELAY_MAX_BODY` (2 MiB) – and
answers with `POST /v1/relay/{pending_id}/answer {status, headers, body}` (the headers `Agent-Hub-Key`,
`Agent-Hub-Time`, `Agent-Hub-Signature`, `Content-Type`, `Retry-After` as the hub sent them; body b64u, at most
`RELAY_MAX_RESPONSE` = 8 MiB; a header value longer than the contract allows is left out) or
`{error:"refused"|"hub_unreachable"|"too_large"}` (`refused` also for more than 16 relays of one session at a time,
`hub_unreachable` also for any unexpected failure of the forwarding, logged by type).
The tool verifies the answer
with its pinned hub key as every agent does; the runner never signs, opens or changes anything of it.
A relay record
of any other session is answered `refused` and logged (`relay_refused`).

### 17.3 Guest control routes (runner → guest, `03-api.md` §7)

- Endpoint: `POST /v1/sessions/{id}/orchestrator/keys`
  - Request → Response: `{hub_url, hub_key:{id,public_key}, platform_root_key}` → `{pairing_id, pub:{kem,sig}, pop, fp}`; only for an active main session while no other session of the VM is (or is becoming) the orchestrator (`state_conflict`); a repeat for the same session before the handover returns the same pairing; the tool failing is `unavailable`
- Endpoint: `POST /v1/sessions/{id}/orchestrator/handover`
  - Request → Response: `{pairing_id, ct, user_id, user_pub:{kem,sig}}` → `{}` (the claim runs in the background); another pairing or no keys `state_conflict`; a repeat of the same handover `{}`
- Endpoint: `POST /v1/sessions/{id}/orchestrator/end`
  - Request → Response: `{pairing_id}` → `{}`; the guest stops the tool and deletes its keys when the session's orchestrator is still that pairing (revoked at the hub, or the session ended while suspended), else nothing
- Endpoint: `POST /v1/relay/{id}/answer`
  - Request → Response: `{status, headers, body}` or `{error}` → `{}`; answers a `relay` pending call (unknown `404 not_found`, a second different answer `409 state_conflict`)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/export`
  - Request → Response: `{}` → `{pairing_id, files}` (the tool's state directory, relative path → b64u, at most 64 files and 1 MiB); `state_conflict` unless the session's orchestrator is claimed, `unavailable` when the state cannot be read (ADR-320 §4)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/import`
  - Request → Response: `{pairing_id, files}` → `{}`; writes the state into this VM's state directory (`agent-orch`, `0700`/`0600`; created when a fresh VM has none, through opened descriptors that follow no link), serves the tool and reloads the agent once between turns;
    only for a running main session (unknown or ended `not_found`, else `state_conflict`), never over another running orchestrator (`state_conflict`), a path outside the directory `request_invalid`, the same orchestrator again `{}` unchanged
  - Running here, also for keys, handover and the Telegram routes: `working`, `idle`, or a main session whose agent resumed its conversation and waits in its terminal without a prompt (`prompt_delivering` after a wake without input - `terminal_wake`, `telegram_wake`, `platform_wake` -, which the runner reports `idle`; ADR-320 §4); a true start waiting for its first prompt is not running
  - Change `ORCHESTRATOR-RESTORE-GATE` (ADR-320 §4, 2026-12-26): the import is also taken by a main session that resumed with a new conversation and waits without a prompt.
    After every import the guest types no prompt until the relaunched agent asked `/mcp-orchestrator` for `tools/list`, at most the time the guest gives the tools (`tools_unavailable` is then reported as `guest.error`).
    This wait has an end from the import on, and only the worker of the reload moves it while a turn runs, so a worker that fails keeps no prompt.
    A worker that cannot start answers the import `unavailable` and takes the claim back, so the hub orders the restore again; a reload that fails is tried again.
    The worker of Codex holds a prompt the same way before its turn; the session stays `idle` meanwhile, so the reload, an interrupt and a stop act as in every idle session.
    The reload runs Codex again on its thread; a thread that has had no turn has no rollout, which the program refuses to resume, so the reload then starts a new thread, whose ID replaces the old one.
    It does so only when the search for the rollout says for certain that there is none; after any read error the thread is resumed as before.
    Every prompt handed over before or during the reload goes to the new run in its order, the first with the reload's sentence.
- Endpoint: `POST /v1/sessions/{id}/orchestrator/telegram`
  - Request → Response: `{text, prompt_id}` → `{event_id, scope_seq, session_id}`; runs `agent-platform telegram-prompt --session` (§17.4a) with `{session_id, task_id, text, prompt_id}` on stdin (the task as the guest recorded it); only for the claimed orchestrator of a running session (another session `not_found`; not claimed, not running or its task unknown `state_conflict`);
    the tool's refusals as in §17.8 item 3 (ADR-706)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/telegram/voice`
  - Request → Response: `{audio, prompt_id}` → `{event_id, scope_seq, session_id}`: a voice message of a linked Telegram account (`audio` its OGG/Opus bytes as b64u, at most 20 MiB; body at most 28 MiB, `VOICE_MAX_BODY`);
    the session checked as for `.../telegram`, the audio transcribed offline in a sandboxed transient unit of its own (`agent_guest.transcribe`: whisper.cpp with the model `small`, a dynamic user, no network, a work directory in RAM, no swap;
    at most 10 minutes of audio and 420 s), then the fixed first line and the transcript handed to the tool exactly as a text of `.../telegram`, with its answers and refusals; audio that is no canonical base64url `request_invalid` (`/audio`;
    the schema checks only the alphabet - `common.json#/$defs/b64u` would cost the control process hundreds of MB for the largest audio -, the route the length and the unused bits of the last character before it decodes, `control_routes.orchestrator.canonical_b64u`);
    no transcript from this audio (the script's exit 65, output of silence only, or the unit ran its 420 s, which is final - measured over the whole call, from before `systemd-run` starts the unit, so a unit that failed otherwise after a start so slow that both together took 420 s is taken as ran out:
    a stated residual risk) `request_invalid` with the cause `untranscribable`, audio longer than 10 minutes `voice_too_long` (nothing was sent);
    the transcription's call failed (the unit could not be run, did not start, a child of it was killed - the script's exit 75, the out-of-memory killer, also one of the whole VM -, the image is broken - the script's exit 69:
    a child could not be run or the engine could not load its model -, or it ended with any other status, or the guest's own wait of 450 s - counted from before its stop of the units a former transcription left - ran out because `systemd-run` or the bus hung or the unit started late;
    the unit stops within `TimeoutStopSec=10` inside that wait, and the guest stops a unit that already runs by its name, `agent-transcribe-<random>`, once that wait ran out; one that a hung `systemd-run` or bus starts only after that stop is stopped with every leftover `agent-transcribe-*` unit before the next transcription and at the control process's start;
    residual risk, stated: a unit whose start the bus delivers later still, after the next transcription's stop of the leftovers, runs beside that transcription until its 420 s end it) `unavailable` with the cause `transcriber_unavailable` (nothing sent, nothing kept);
    a hand-over of the same `prompt_id` that still runs `state_conflict` with the cause `voice_in_progress`, a voice message that needs a transcription while another one runs (one at a time) `state_conflict` with the cause `transcriber_busy` (nothing transcribed in either case); audio and transcript never logged or journaled (ADR-835; `03-api.md` §7.1)

### 17.4 The account `agent-orch` in the guest

`install.sh` creates the system user and group `agent-orch` (no login, no home, no network: the last rule of
`agent-sessions.nft` drops everything it sends) and installs the agent tool with its pinned wheels to `/opt/agent-orch`
(`root:agent-orch`, directories `0750`, files `0640`: neither the session users nor the API process can read or start
it; `images/README.md`).
The state directory `/var/lib/agent-orch` is `0700` of `agent-orch`; the session users (and so
Claude Code) cannot enter it.
The guest control process (root) runs every tool command as `agent-orch` (`runuser`,
environment `AGENT_PLATFORM_HOME=/var/lib/agent-orch/state`, `AGENT_PLATFORM_RELAY=/run/agent-guest/orch.sock`, nothing
inherited); the MCP server runs as the transient unit `agent-orch-mcp` of that account.
`orch.sock` is
`root:agent-orch 0660` (JSON lines like `api.sock`, op `relay`); the MCP socket lies in `/run/agent-orch`
(`agent-orch:platform 0710`), so only the account and the API process (`platform`) reach it.
When the session is
stopped or failed, when the runner ends it (§17.1) and at the start of the control process when the recorded
orchestrator session no longer runs, the guest stops the unit and deletes the state directory's content (keys
included); a suspend keeps it (§17.6).

### 17.4a The agent tool in session mode

Session mode is the environment `AGENT_PLATFORM_RELAY` (the absolute path of `orch.sock`).
The guest calls, as
`agent-orch`, with the JSON input on stdin and one JSON object on stdout (the tool's usual result):

- Command: `agent-platform pair --session`
  - stdin → result: `{session_id, hub_url, hub_key:{id,public_key}, platform_root_key}` → `{ok:true, state:"waiting", pairing_id, pub:{kem,sig}, pop, fp}`; fresh keys in the state directory (a pending session pairing is replaced); nothing secret is printed
- Command: `agent-platform pair --session --handover`
  - stdin → result: `{pairing_id, ct, user_id, user_pub:{kem,sig}}` → `{ok:true, state:"connected", agent_id, user_id}`; opens `ct` with the pending keys, claims through the relay, requires the anchor's keys to equal `user_pub` and `GET /v1/me`, stores the state; a failure (`pairing_failed` with `reason`) deletes the pending pairing
- Command: `agent-platform telegram-prompt --session`
  - stdin → result: `{session_id, task_id, text, prompt_id}` → `{event_id, scope_seq, session_id}`; anything else on stdin (a malformed ID, a blank or too long text) is `invalid_argument` before the hub is asked;
    checks with `GET /v1/me/orchestrator` that the hub names exactly this task as `orchestrator` (the user's hosted orchestrator, ADR-763), this session as its newest main session and the orchestrator's `status.phase` as `running`, `connecting` or `paused` (nothing written otherwise:
    `orchestrator_starting` in the phases `starting` and `waiting`, whose main session is on its way, `not_orchestrator` in `ended`, `stopping` and `closed`) and sends the text as a `prompt` of that task with `channel: "telegram"` and the event ID `prompt_id` (`tasks.send_prompt`, through the relay;
    ADR-706) with `running_only`, so the hub never starts a main session or reopens the task for it: a main session that ended or a task closed after the check is the hub's `409 orchestrator_unavailable` (`not_running`, decided under the task's locks, nothing stored), answered `not_orchestrator` - a Telegram text never restarts an ended orchestrator by construction;
    the hub's `409 event_conflict` for that ID (the update's prompt was handed over before, by this device after a lost answer or by another device that served the bot) is `prompt_taken`.
    A command of `relay.SESSION_REFUSED` but for the guest's exact command line: the model cannot run it
- Command: `agent-platform mcp --socket <path>`
  - stdin → result: serves `POST /mcp` (HTTP/1.1, JSON-RPC 2.0, JSON answers, `202` for notifications) on the unix socket `<path>` (mode `0666`; the directory guards it) until `SIGTERM`

Every signed request of the tool goes through the relay: one JSON line `{"id":<int>,"op":"relay","args":{method,
target, headers, body}}` on `orch.sock` (`body` b64u, `headers` the four `Agent-*` headers and `Content-Type` for a
body), answered `{"id":…, "ok":true, "result":{status, headers, body}}` or `{"id":…, "ok":false, "error":
"refused"|"hub_unreachable"|"too_large"|"timeout"|"unavailable"|"request_invalid"}`.
The tool sends no anonymous
request in session mode (`not_in_session`) and verifies every answer with the hub key pinned from the `pair
--session` input.

### 17.5 The second MCP server (session API, `03-api.md` §8)

`POST /mcp-orchestrator` on `127.0.0.1:7700` authenticates like `/mcp` (session token bound to the peer UID); it answers
only the session that is the **claimed** orchestrator (any other session `404 not_found`) and forwards the JSON-RPC body
(≤ 1 MiB) to the tool's MCP server on `/run/agent-orch/mcp.sock`.
Claude Code gets the server (`orchestrator`, tools
`search` and `run`, KOR-63) from `/opt/agent-guest/mcp-orchestrator.json` as a second `--mcp-config` only after the
claim (the reload once between turns - `idle`, or resumed and waiting in its terminal -, then every launch of the claimed session, also its resume after a pause in the same VM;
the route answers while the session starts or runs); Claude Code never starts the tool.
In session mode the tool runs only the guest's own command lines (`pair
--session [--handover]`, `mcp --socket <path>`, `telegram-prompt --session`) and every command its user may run, but
those of the deny-list `relay.SESSION_REFUSED` (ADR-1528: the person's passkey, account-security and approval steps,
and the commands that act on this computer - no local login, pairing, registration, recovery, installation, window or
long-running server), and refuses every option that writes or reads a path (`--output`, `--config`, and since ADR-908
`--file`; also abbreviated, as the parser takes any unambiguous prefix, `relay.path_option`): the session cannot make the
account overwrite its own key store, nor attach it to a prompt.
It passes files on only with `--attach`, which names an
attachment of a prompt (`tasks.attached`).

### 17.6 No context checkpoint, no idle suspend, the end

An orchestrator session (a row in `runner.orchestrator`) never becomes due for a context checkpoint (§6, KOR-33): it
reads every scope of its user, and a checkpoint sealed under its workgroup's key would show that to every reader of the
workgroup.
Billing is unchanged.
Nor is it suspended when idle (§6.3): a suspend would end its run, and the guest keeps
the keys only while the session runs; the guest ends the orchestrator only when the session is stopped or failed (and
when the runner ends it).
The runner deletes the row once the session ended or its pairing moved to the next main session (§17.7), together with a checkpoint still due
for it and a terminal noted as open from before the pairing, whose end would ask for one.
A session that once was the orchestrator never gets a checkpoint either: it keeps a mark in `runner.orchestrator_session` (runner migration `20270102034527_orchestrator_session`) that outlasts the row, so nothing that arrives late asks for one.
The mark is written with the pairing, and for a takeover (§17.7) before the new session's guest gets the state.
It ends a request still due, and one that arrives at the same moment holds neither the wipe of the task nor the next session's start.
Since the turns of such a session make no request, a session that worked is held on its VM and its device (`workspace_incomplete`), whatever an earlier checkpoint said; the switch to a new golden still moves an orchestrator whose state is kept (§17.7).
An export that began before the pairing is checked again in the transaction that would store its checkpoint: the archive is dropped, and its answer about the workspace does not count.
The same check drops an export that ends after the wipe of its task: the session's row is gone, so nothing of it is stored again.
A session at rest is reported without waiting for a request from before the pairing, which is never taken, and always as `unknown`: an answer about its workspace from before the pairing does not count.
The pairing writes the session's row in `runner.context_session` where it has none, so a session paired before its first request is reported too.
Once the mark is committed the export loop runs at once, so a session at rest is reported then and not at the loop's next poll.
A person's terminal on it is counted and held like on every main session (ADR-4681 section 8).
The relay also stops once the verified log no longer shows the organization private with the task owner as
its only user (§17.2), and only the pairing's own key (`Agent-Key` = `agent.<pairing id hex>`) is relayed.

### 17.7 The hosted orchestrator across a pause and a VM switch (ADR-320 §4)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), step P4): the
> guest seals the orchestrator's state to the central executor, which opens it for the move and seals it to the boot
> key of the new VM's guest; the runner stores that ciphertext in a table of its own and no longer seals it under
> `CK` (the state of a guest without a boot key the runner seals to the central executor's public key itself); from P4
> it re-seals every row left in `runner.orchestrator_state` to the central executor at each of its starts, so the table
> is empty before the strip.
> The text below describes the state built today.

The hub keeps the **hosted** orchestrator (`hub.hosted_orchestrator`) when its session is suspended (a device restart,
a runner release).
The VM is stopped and kept: the guest keeps a claimed orchestrator whose session is
`suspended` or `resuming` when its control process starts again and serves the tool once the session runs, then reloads
the agent with the second MCP server between turns.
A suspend whose VM keeps running (a billing, model or golden pause:
only the agent's unit stops) keeps the claim and the tool's server; the resume on the same VM (a golden pause only when
the session is woken before the switch moves it, which otherwise takes it to the new guest, below) starts the agent anew, and every launch
of the claimed orchestrator's session carries `/opt/agent-guest/mcp-orchestrator.json`
(`agent_guest.orchestrator.launch_configs`), which `/mcp-orchestrator` answers from `agent_starting` on (§17.5).

For a VM switch (ADR-093), a VM made anew after a failed restart (HOT-34) or a move for lack of room (HOT-48) the
runner keeps the claimed orchestrator's state (`orchestrator.moves`, table `runner.orchestrator_state`, migration
`0049`): at every reconcile while the session runs, before the golden switch pauses its idle sessions (retire hook
`orchestrator.state`, `pause`) and before a running VM is stopped or deleted (`flush`), it reads the state
(`.../orchestrator/export`) and seals it as `nonce ‖ AES-256-GCM(CK_epoch, canonical({pairing_id, files}))` under the
task owner's newest credential key it holds, AAD `P‖"orchestrator-state\0"‖canonical({"epoch","owner","pairing","session"})`;
without a `CK` nothing is kept (`cred_key_missing`).
The state is kept again whenever the read differs from the kept one
(another VM, another pairing, other bytes: `state_sha256`, migration `20261212103501_orchestrator_claim`), so a move
never restores the state of the claim's time.
The row never leaves the device.
**Takeover by the next main session** (the owner's decision of 2026-12-22, ADR-940 §7 amendment): the sweep of
`orchestrator.work` keeps the `handed_over` row of a main session that ended, and its kept state, for
`work.TAKEOVER_SECONDS` (30 days) after the session's `ended_at`; later it is forgotten as before.
Once the hub lists its pairing as `revoked` (§17.1), the row and the state are deleted at once.
A hub `restore` for a new main session that has no row here is `moves.adopt`.
The device takes the parked row over only when its own rows agree: the same task and owner, both main sessions, the old
one ended within the bound, the state kept for the ordered pairing and that owner, and `work.fit` holds for the new
session.
The state then opens under the ended session's AAD only, the new VM imports it, and the row and a state sealed anew
under the new session's AAD belong to the new session; `claimed` is reported.
A new session that does not run reports nothing, and the hub's next order retries.
A failure of the guest reports `missing` with the state kept, and the hub's restore bound ends one that keeps failing.
A refusal by the device's own rows, or a state it cannot open, reports `missing` with nothing kept, and the hub revokes
the agent.
The retire hook vouches for a paused
orchestrator session whose state is kept for the pairing it holds, so the golden switch moves it although it has no
context checkpoint; every other session with a handed-over orchestrator it holds with `checkpoint_missing`, a hold that
binds (`RetireHook.binds`): no other hook's vouch moves it, and neither a switch by hand nor that of an outgrown guest
covers it.
Before the move the golden switch pauses such a session itself (`Deliverer.pause`: an idle main session the
hub marks `orchestrator_kept` in the desired state, `hosted.keeps_on_suspend`, whose state is kept here), the one
exception to §17.6's rule that an orchestrator session is never suspended: without it the VM of the hosted orchestrator
stayed on the old golden after a runner release (2026-12-10, its old guest without the route `orchestrator/telegram`).

The runner measures the claim and the hub decides (ADR-820): at every reconcile the read of a handed-over orchestrator
whose session runs is its claim in the session's VM.
A change goes to the hub as the outbox item `orchestrator_claim`
(`{session_id, pairing_id, claim, kept, outcome, at}`, once per change of `runner.orchestrator.claim` and
`claim_outcome`): `claimed`, or `missing` - not claimed although this device saw the claim (it reported `claimed`, or
keeps a state of the pairing), as on a new VM - with `kept`, whether a state of the pairing is kept here.
While the
hub holds the claim `missing` (`hub.agent.vm_claim`) it lists the item `restore` in `orchestrators` (and hints the
device, `session.orchestrator`, when a report makes it list one, so the restore does not wait for the next reconcile);
the runner opens the kept state and the guest of the session's VM takes it (`.../orchestrator/import`: it serves the tool's MCP server and
reloads the session's agent with it between turns, so the orchestrator's tools are back), then reports `claimed` with
the outcome `restored`.
The hosted orchestrator's status is `connecting`, not `running`, while the claim is `missing`.

No prompt reaches the hosted orchestrator before its tools are back (`orchestrator.gate`, ADR-320 §4, change of 2026-12-26).
The hub names the rule in the device state, `orchestrator_gate` `{hold_s, since}` on the main session (03-api §4.5), and the runner applies it with its own measurement.
`runner.orchestrator.confirmed_vm_id` is the VM in which this device last found or put the claim (`moves.measure`, `save`, `restore_ordered`, `adopt`; migration `20261226101959_orchestrator_gate`).
While the session's present VM is another one, or its claim is `missing`, every prompt is refused with `orchestrator_restoring` before it goes to the guest, and its sender tries again with the same prompt ID.
All senders go through `prompts.speaker.register`, and the one other hand-over (`github.autofix`) asks the same gate.
A resume for such a prompt goes without it, with the reason `platform_wake`, so the session becomes `idle` and is measured and restored while the prompt waits.
After `hold_s` seconds since the first prompt held in this VM (`held_vm_id`, `held_since`; a resume from `suspended` starts them anew), and at once with `hold_s` 0, the prompt goes out with a sentence in its sender line that names since when the tools are missing.
The runner logs `orchestrator_gate held` and `orchestrator_gate without_tools`.
A session whose guest lacks the change `ORCHESTRATOR-RESTORE-GATE` is not held, since such a guest takes no import before the first prompt.

No state of the pairing here (`state_missing`), one that does not open (`state_invalid`) or one sealed under a
credential key epoch this device does not hold (`cred_key_missing`: it cannot be opened here either) is reported
`missing` with nothing kept (`moves.UNKEPT`): the hub calls the claim `lost` and revokes the agent (`session_ended`), so
the page "Orchestrator" connects the session anew; any other failure of the restore is reported with the claim still
`missing` and kept, and the hub orders it again - within its own bound: a claim still `missing` after 1800 s of ordered
restore (`RESTORE_BOUND_SECONDS`, counted only while the session is `working` or `idle`, from the later of the hub's
time of its first `missing` report and the session's last resume, `hub.agent.vm_claim_missing_since`) becomes `lost`
and revokes the agent, at the next report or by the hub's job `agents.restore_bound`; a paused session keeps its agent
and its kept state, and gets a further full bound after its resume.
The device keeps no bound or count of
its own.
The device view `GET /v1/device/sessions/{id}/orchestrator` names the hub's stored claim (`pairing.claim`:
`claimed`, `missing` or null); §17.8 answers a text "reconnecting" only for an `active` pairing with `claim` `missing`.
The session's conversation continues from the task's messages; the agent is the same, no new
approval.
A move to another device does not carry the state: that runner keeps no row of the pairing and measures
nothing (the residual of ADR-320 §4).

### 17.8 The hosted orchestrator over Telegram (ADR-706)

The runner of the device that runs the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) carries the orchestrator's
conversation to and from its owner's own Telegram bot.
It holds the owner's `telegram_bot` record
(`04-crypto.md` §4.4, read like every credential record, §2.6) and opens the token only in memory.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3).
ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile` and
the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.
The owner's options (ADR-706): A - a named, open deviation
until the central executor runs the bridge, at the latest until P6, with its package step added to ADR-538; B - hold
back polling, sending and linking until the central executor exists and ship only the parts without the token.

**Client** (`agent_runner.telegram.client`): only eight Bot API methods - `getMe`, `getUpdates` (long polling; never a
webhook – the runner has no inbound port; it asks only for the update kinds `message` and `edited_message` - a
`channel_post` would only be refused, and one that arrives anyway is), `sendMessage` (plain text, or for the mirror
`parse_mode` `HTML`, ADR-706 §11; no link preview: `link_preview_options` `{"is_disabled": true}`; a fixed text that
settles a prompt, a voice message or a file as a reply to it: `reply_parameters` `{"message_id": ...,
"allow_sending_without_reply": true}`, ADR-706 §6), `sendChatAction` (`typing` only, item 4), `setMessageReaction` (the receipt, ADR-706 §12),
`setMyCommands` (the command menu, ADR-706 §12),
`deleteWebhook` (`drop_pending_updates` false: only to remove
a webhook set for the bot elsewhere, item 5; it never sets one) and, for a voice message (ADR-835) or a picture or a
file (ADR-908), `getFile` - and the
download of a path `getFile` named (`GET <API>/file/bot<token>/<path>`, the path of plain segments only, read with a
hard cap of `client.FILE_MAX_BYTES` = 20 MiB, Telegram's own download bound: a larger answer is `FileTooLarge`, its
bytes not kept - one whose `Content-Length` names more is refused before any of its body is read).
`split_text` cuts a longer text into parts of at most 4096 UTF-16 code
units, preferably after a blank line, a line break or a space, never inside a character, and leaves out a part of only
whitespace (Telegram refuses an empty text with `400`).
Telegram's answers are a
closed list of kinds (`unreachable`, `bad_request` 400, `unauthorized` 401, `forbidden` 403, `conflict` 409,
`rate_limited` 429 with `retry_after` - the body's, else the header's, else 30 s, at most 3600 s -, `server` 5xx,
`invalid`); the token is part of Telegram's URL, so no exception and no log line the client raises or writes carries a
URL or the token (the records of the `httpx` logger that name the Bot API host or a token are filtered out; `httpcore`
logs no URL path; no logger's level changes).
The clients of one bot share one pause (`bot.pause_of`, in the daemon's
memory per owner and bot, forgotten at a restart): a `429` to any of them holds it for `retry_after`, and meanwhile
every call raises `rate_limited` with the remaining wait before any request.
Hermetic tests use a double of the Bot API
with every answer form.

**Bridge** (`agent_runner.telegram`, runner migration `0077_telegram`, tables `runner.telegram_poll`,
`runner.telegram_update`, `runner.telegram_out` and `runner.telegram_notice`, and since ADR-993
`runner.telegram_question` of runner migration `20261211193735_telegram_question`: the orchestrator's questions the
mirror sent as a poll or as answer buttons, whose first vote or press of a linked account becomes its prompt and which
are closed after it, `telegram.questions`; 02-data-model.md §4), aligned by the
reconcile step 8 (§2.2) and every 5 s by the daemon task `telegram`; per owner two asyncio tasks, the poller and the
mirror; no blocking call runs on the runner's event loop and no network wait inside a transaction:

1. Which owners: an owner is served on the device that runs the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) (a
   main session whose effective profile is the built-in `orchestrator` in the owner's private organization).
   The
   runner holds no order of the owner's hosted orchestrators: the hub names the session.
   The runner starts with the
   newest such main session on this device; the session stays in `telegram_poll` after it ended, so the fixed "not
   running" text can answer, until a newer one replaces it.
   The hub decides whether this device serves the owner with
   that session: right before every `getUpdates`, and again before the updates a long poll returned are handled, the
   poller sends its status with the session (item 6) and goes on only when the hub took it (the row is then `served`;
   the mirror sends only for a served row), so a device whose session moved stops at its next pass whatever its own
   state, and neither takes nor confirms an update (Telegram keeps it for the device that serves).
   When the hub
   refuses the status with `403` (the hub names another session or device, or none), the owner is retired on this
   device and the row takes the next of the owner's hosted orchestrator main sessions here (newest first, cyclic).
   A
   retired owner is asked of the hub again every 30 s with that session, before the record is opened (unless the
   cached record is newer: then it is opened and checked first), and is served again once the hub takes the status -
   so the channel comes back when the hub names this device's session again (ADR-706 §10); a newer session clears the
   retirement too.
   A `404` (no record at the hub) or an unreachable hub skips the poll.
   A `5xx` or `429` of the hub
   to the status says nothing about who serves the owner: the poller waits its backoff (a `429` at least its
   `Retry-After`), as for an unreachable hub, and the row stays `served`; any other refusal ends `served` until the hub
   takes a status again.
   The first alignment of a daemon (`Bridge.align`) and `Bridge.stop` of an owner end `served`
   too: the hub took those statuses before, so the mirror sends nothing until it takes one of this daemon.
   An owner without a cached
   `telegram_bot` record gets no task and no hub request, only the row that remembers its newest hosted orchestrator
   main session while that one runs (the hub lists the profile of a running session only), so a session that ended
   before the credential refresh brought the record in is served all the same and answers with the "not running"
   text.
2. Each pass reads the record (`telegram.bot.opened`: the body and the token only inside it).
   A new record version
   or another record (another record ID: a disconnect and a new connection, which starts at version 1 again) starts at
   `unchecked`, with no version confirmed and the row not `served` until the hub takes a status; a record of another bot also starts `update_offset` at 0 and deletes the former bot's
   `telegram_update` rows (Telegram numbers updates per bot).
   `getMe` (after every start of the daemon and every new
   record version) must answer the record's `bot_id`, else the state is `mismatch`; `mismatch` and `token_revoked`
   stop polling and sending until the record changes; the record's bot is `ok`.
   Then the hub's check (item 1) and one
   long poll `getUpdates(offset, 25 s)` for at most `client.UPDATE_LIMIT` (20) updates, so its worst case (texts of
   4096 UTF-16 code units escaped as `\uXXXX`, replies that carry the replied-to message, about 70 KiB an update)
   stays well below the 4 MiB cap of an answer (`client.MAX_BODY_BYTES`).
   An answer over the cap all the same is asked
   again for one update; one update alone over the cap is skipped - its `update_id`, read from the answer's start, is
   confirmed without handling it (after the hub's check), its sender not told, as its chat is in the part not read -,
   so no sender blocks the channel; an answer whose start names no update is `invalid` (the backoff).
3. Updates are handled in order, each recorded in `telegram_update`, and its offset is confirmed (`update_offset`; the
   next `getUpdates` confirms it at Telegram) only after it is settled (`accepted`, `uncertain`, `refused` or
   `answered`); an update that must wait (`held`) stops the batch, which is offered again after 5 s (after the bot's
   pause when that is longer), and a pause of
   the bot (item 5) ends the batch before its next update.
   After a week without an update Telegram chooses the next
   update ID at random, also below the stored offset, and returns those updates for the former offset: a non-empty
   answer of only IDs below `update_offset` is such a renumbering, so the offset starts again at the lowest ID returned
   and the `telegram_update` rows of the former numbering are dropped (`store.renumbered`) - the updates are handled,
   not dropped for good (only new IDs within ten below the former offset Telegram itself takes as confirmed, a chance of
   about one in 10^8), and a pass never ends at once on an answer it settled nothing of.
   A link (below)
   ends the batch as well: the rest is judged at the next pass with the record that names the new account.
   The
   version and ID of the record the link wrote are kept (`telegram_poll.linked_version`, `linked_record`); while the
   cached record is that record at an older version (its re-read after the write failed, and the hub sends the writing
   device no change notice), the pass fetches the record first and, when that fails too, waits without a `getUpdates`,
   so no text of the new account is judged with the older record.
   Once the cached record holds that version, is another
   record (a disconnect and a new connection) or none, the wait ends for good (both columns cleared).
   Right
   after a batch that settled an update, `getUpdates(offset, 0)` (one update at most, its answer not read) confirms the
   new offset at Telegram before the hub is
   asked again (a failure is logged; the next `getUpdates` confirms it), so a device that loses the owner hands nothing
   it settled to the next one.
   - Only a `message` with text from a person (`from.is_bot` false) in a private chat whose sender is in the record's
     `accounts` with that chat is a prompt.
     A sender who is not linked, a group, a supergroup, a channel post, a bot or
     any other update gets no answer (counted `refused`).
     A voice message of a linked account (`voice` with a
     `file_id` and a `duration`, not forwarded - a forwarded one is a forwarded message, below -, not edited;
     ADR-835) is a prompt as well, whose text the guest
     transcribes: one over 10 minutes by its `duration` (`media.VOICE_MAX_SECONDS`) or over 20 MiB by its `file_size`
     gets the fixed "too long" or "too large" text before anything is downloaded; else, right before each hand-over
     (the session runs and its golden has the guest change `ADR-835`, else the update is kept as for an older guest),
     the runner downloads the audio (`media.fetch`: `getFile`, then the download; in memory for that hand-over only,
     never on disk or in a log) and hands it to `POST /v1/sessions/{id}/orchestrator/telegram/voice` `{audio,
     prompt_id}` with the event ID of the text path.
     A file over the bound (by `getFile`'s size, the cap, or Telegram's
     "file is too big") gets "too large", any other `400` and a `404` of `getFile` or the download (also a `2xx` with `ok: false` and such an `error_code`, and a `getFile` answer without a usable `file_path`) the text that the voice message
     could not be fetched from Telegram and should be sent again (`texts.NOT_FETCHED`), a `401` stops the bridge
     (`token_revoked`), every other failure of the download keeps the update without an unknown outcome - one that did
     not reach Telegram or ran out of time (`unreachable`) is not downloaded again before `inbound.VOICE_HOLD_S` -,
     within `MAX_HOLDS`, after which a download that failed in the last pass gets `texts.NOT_FETCHED`.
     A pass while the
     bot's pause after a `429` holds downloads nothing and counts no pass.
     Each pass that downloads is counted in the
     update's stored `attempts` before the download starts (`inbound._count_pass`): a daemon that crashes during the
     download or the hand-over (a crash loop) never reaches a hold, so it is bounded only by `inbound.MAX_VOICE_HOLDS`
     (81 passes, 80 hand-overs).
     The guest's
     `request_invalid` with the cause `untranscribable` or `voice_too_long` gets that fixed text (nothing was sent);
     `unavailable` with the cause `transcriber_unavailable` (the transcription's call failed; nothing was sent, nothing
     judged) keeps the update without an unknown outcome, for a later hand-over, until `inbound.MAX_UNAVAILABLE_HOLDS`
     (5) such answers in a row (a failed download between them keeps the count) settle it with "not delivered" ("may not have arrived" after an unknown outcome) - the
     owner's later texts wait behind it - (a restart forgets the count); this hold, a refusal
     that keeps the update and an outcome nobody can tell of a voice message are neither downloaded nor handed over
     again before `inbound.VOICE_HOLD_S` (30 s; the poller waits that long for that update; a kept one ever more
     rarely, `inbound._space`); after `MAX_HOLDS` passes it is kept with a word to its chat;
     `state_conflict` with the cause `voice_in_progress` (a former hand-over of it still runs in the guest) keeps the
     update with an unknown outcome, the cause `transcriber_busy` (the guest transcribes another voice message; one
     at a time) without one, and neither downloads nor hands it over again for `inbound.VOICE_HOLD_S` (30 s; the
     poller waits that long), for `inbound.VOICE_HOLD_MAX_S` from the first such refusal since its last hand-over with
     another outcome or since a restart (the guest link's
     `VOICE_TIMEOUT_S` and one more wait) - not ended by `MAX_HOLDS`, though these passes count in the stored
     `attempts` -, then the message is kept like any other the orchestrator cannot take, its chat told so
     (`texts.KEPT`), and handed over again until it is 23 hours old (`inbound._park`); the
     waits live in the daemon's memory and start anew after a restart, but the update's stored passes end the hold
     after `inbound.MAX_VOICE_HOLDS` (81) passes in all, so a restart never makes it endless; every fixed text of a
     voice message after its download or hand-over that is kept for the bot's pause is owed and goes after the pause
     without a new download or hand-over, however long the pause lasts; the owed text lives in the daemon's memory too
     (the wait of its update, dropped when the update settles, whatever it reads as then, at the owner's next update
     after a record of another bot, and when the owner's bridge stops or the owner retires here, `inbound.forget`, after
     which a hand-over still running keeps nothing): a restart forgets it, and the next pass downloads and hands the voice
     message over again - the guest answers it again; the update's stored passes bound such repeats: a voice
     message without a wait whose stored passes reached `inbound.MAX_VOICE_HOLDS` (81) is settled with "not
     delivered" ("may not have arrived" after an unknown outcome) without a download.
     A download is bounded as a whole (`client.DOWNLOAD_MAX_S`, 180 s; `unreachable` beyond it),
     asks for the bytes as stored (`Accept-Encoding: identity`) and takes only them: a `Content-Encoding` other than
     identity is refused (`invalid`) before any of its body is read, and the body of a refusal is read as it arrives,
     never decoded, up to `client.MAX_BODY_BYTES` at most (every request of the client asks for the bytes as stored).
     Every update that follows a voice message of a batch - a text as well - is handled only after the hub took the
     poller's status again (`bridge.serving`; only after a voice message of a linked account that is downloaded and
     handed over, not one answered at once or a stranger's): a voice message holds the batch behind it for about 820 s
     in the worst case - `getFile` (`TelegramOptions.timeout`, 30 s, bounded as a whole), the download
     (`client.DOWNLOAD_MAX_S`, 180 s, bounded as a whole), the hand-over (`guestlink.client.VOICE_TIMEOUT_S`, 580 s,
     bounded as a whole) and the fixed text after it (`sendMessage`, 30 s, bounded per phase of the request - connect,
     write, each read - not as a whole); the store's writes and the hub's status come on top.
     Every
     other answer is that of a text.
     A document, a photo or an audio file of a linked account (ADR-908, the owner's
     decision of D-835-2) takes the voice message's path - its size checked by what Telegram names, the download right
     before each hand-over, the same holds and bounds, the hub asked again after it - to the guest route
     `POST /v1/sessions/{id}/orchestrator/telegram/file` `{data, name, type, caption, album, prompt_id}` (the hand-over
     bounded as a whole by `guestlink.client.FILE_TIMEOUT_S`, 610 s, so a file holds the batch behind it for about
     850 s in the worst case), whose tool
     attaches it to a prompt of the orchestrator's task (the caption after a fixed first line); its texts for a file
     too large, not fetched or refused by the tool are `ATTACHMENT_TOO_LARGE`, `ATTACHMENT_NOT_FETCHED` and
     `ATTACHMENT_REFUSED`.
     A guest without the change `ADR-908` gets the fixed text that files are not accepted yet,
     once per album (`media_group_id`; the albums answered live in the daemon's memory, at most `inbound.ALBUMS_MAX`).
     A sticker,
     an animation (which Telegram sends with a `document` field too), a video, an edited message or any other message without text of a linked
     account gets the fixed text that only text and voice messages, pictures and files (and the text of forwarded
     messages) reach the orchestrator, once per album too (an album of videos); a forwarded message (`forward_origin`, ADR-911) is a
     prompt: its text or caption in a block marked as written by someone else, with its origin as far as Telegram
     reveals it (`telegram.forwarded`), and its photo, file, voice message or other part named there as not passed
     on (a forwarded picture or file is never attached); a forwarded `/start` is a forwarded message, never a link.
     The hub's answer to a taken status names the gap
     and the wait (`forwarded_group` `{gap_s, wait_s}`, `03-api.md` §6.1; `inbound.take_group`): the own texts and
     forwarded messages of one linked chat sent within `gap_s` (by their `date`) of each other form a group when one
     of them is forwarded and their text fits a prompt: one prompt, in the order sent, with the first message's event
     ID (`inbound.group`); its other messages are marked `delivering` with that ID at the first hand-over (the group is
     then frozen) and settled with the first one's state, and the offset goes past the last one.
     A group, or a text of
     the user, that ends the batch waits until `wait_s` after its `date` by the sync runtime's wall clock, at most
     `wait_s` on the monotonic clock (`inbound.gather_wait`).
     Without the hub's values nothing is grouped and nothing
     waits, and `decision_missing` is logged once.
     A service message in
     that chat (a message pinned, a setting changed: `inbound.SERVICE_FIELDS`) is settled without an answer and not
     counted `refused`, as nobody wrote it.
   - `/start <code>` of a person in a private chat while a `telegram.link` of the owner is open (`03-api.md` §4.10),
     also from an account that is not linked yet: the code is parsed and its hash compared with `code_hash` in
     constant time.
     The open request and its wrong attempts are kept in the daemon's memory only (one per owner; a
     newer request replaces it).
     Wrong codes are counted per sender (the Telegram user ID): a sender's fifth wrong code
     bars that sender from the request (counted `refused`, nothing compared any more), never the request itself, so a
     stranger cannot end the owner's link; its expiry (10 minutes) ends it `timeout`, and so does its follow-up
     `{cancel: true}` (the web's "Close": the open link is dropped and the request answered `failed` `timeout` at once;
     a cancel that comes while a matching `/start` already writes the record is ignored, any other follow-up body too).
     A request counts the wrong
     codes of at most 1000 senders; any further sender is barred at once, except the owner's own linked accounts
     (`on_start`'s `linked`), which strangers who fill the count never bar.
     On a
     match the device writes the record's next version itself with the account (`user_id`, `chat_id`, `linked_at`)
     added: it reads and verifies the current record, adds the account to that body (a known `user_id` gets the new
     chat; at most 10 accounts) and seals it at version + 1 under the newest `CK` epoch
     (`PUT /v1/device/credentials/{owner}/telegram_bot` with `expected_version` and the `request_id`); a
     `version_conflict` reads the record again and adds the account to the new body, so a change the owner made in
     between (a removed account) is never lost (`credentials.cache.put`, which seals one body for every attempt, is
     not used).
     Then the request is answered `final` and the end-to-end notice goes into that chat once per linked
     account (`telegram_notice`).
     An answered request never links again; without an open request nothing is linked.
     A request for an owner without a `telegram_bot` record (none cached and the hub answers `404`) is answered
     `failed` `credential_missing` at once; an unreachable hub or another refusal proves no absence and keeps it open.
     A `/start` without a code from an account that is already linked is no link attempt: it is settled `answered`
     without an answer, never a wrong code and never `refused` (a stranger's bare `/start` still counts as a wrong
     code of an open request); any other `/start` of a linked account that links nothing is settled without an
     answer and never counted `refused` (a wrong code still counts as that sender's miss).
     A `/start` is not compared
     while the bot's pause holds; a link-failed text or a notice refused for the pause keeps the update with the text
     it is owed (`telegram_update.owed`, decided then), and the next pass sends that text without comparing again,
     whatever the record says by then.
     The notice is recorded (`telegram_notice`) only after Telegram took
     it.
   - **Kept** (ADR-706 §4, amendment of 2026-12-24): a message the orchestrator cannot take is never dropped for it.
     Its offset stays unconfirmed, so Telegram holds it and the row (`held`, `kept_at`, `told`) names no text; it is
     offered again every `bridge.IDLE_S` (30 s) and handed over as soon as the orchestrator can take it, also by a new
     session of it, in order and with the same event ID.
     The chat is told once per message and reason (`inbound._tell`): the reason's text with the page's link
     (`texts.LINKS`, `texts.with_page`), `texts.RECONNECTING`, or `texts.KEPT`; logged `kept ... reason=` once per
     reason.
     The messages behind it are kept as well (`bridge._behind_kept`, `inbound._keep_behind`); the chat of another linked
     account gets the reason of that pass itself (`inbound.reason_now`) instead of `texts.KEPT`.
     What the bridge answers
     itself is answered at the next pass, within `bridge.IDLE_S`.
     Bounds: the message's age (`inbound.KEPT_MAX_S`, 23 h, by its Telegram `date`; then `texts.NOT_KEPT`, or "may not
     have arrived" after an unknown outcome) and `client.UPDATE_LIMIT` (20) messages told at a time (the last one
     `texts.KEPT_LAST`).
     A kept voice message or file is downloaded again only after about the time it was kept so far (30 s to
     `VOICE_HOLD_MAX_S`).
     In the following, a fixed text "at once" means kept with that text.
   - A text of a linked account, by the state of the served session: ended, stopping or no longer known on this device
     → the "not running" text; paused or running with its orchestrator revoked (`runner.orchestrator` `ended`) →
     `texts.NOT_CONNECTED`, and a paused one is not resumed (the
     bridge never restarts the orchestrator and never pairs an agent); paused (`suspended`, or `resuming` while the
     resumer counts a failed attempt for it, `Resumer.attempts`: a `retry` of any path after the `resuming` transition;
     after a restart of the daemon that count is gone, and such a text is kept until a prompt delivery resumes the session) → resumed by the existing path (`prompts.resume` under the delivery's
     lock, with the session read again under that lock: resumed only while it is still resumable there
     (`deliver.RESUMABLE`), never a second time after a delivery or a wake resumed it, never while its backoff after a
     `retry` runs (`Deliverer.backoff`, as a prompt delivery backs off), and never while `billing.pause.deferred` holds
     it - its organization's credit used up or a model pause, as a prompt delivery and a wake, §10.7: it stays paused)
     and the update `held`.
     Credit used up is told at once (`texts.NO_CREDIT`, reason `credit_exhausted`, `billing.pause.no_credit`).
     The resume carries the reason `telegram_wake` (`records.TELEGRAM_WAKE`, kept as the
     session's `resume_reason`): no prompt of the runner's queue follows it, so - as for a session woken for a
     terminal (`terminal_wake`) - the journal makes the session `idle` once its guest reports the resumed agent ready
     (`prompt_delivering`, `sessions.journal`), and a later pass hands the text over; paused or running without a
     `runner.orchestrator` row, or with a row whose keys are only `registered` → the runner first asks the hub how the
     orchestrator's connection stands (`GET /v1/device/sessions/{id}/orchestrator`: `requested`, or the session's live
     `pairing` with its ID and state) - only the owner's browser connects an orchestrator (the page "Orchestrator",
     ADR-082 §6; that an agent with full access cannot is a defect to be opened, ADR-4749 section 4, A3), so a main session started without that page has none.
     Where waiting cannot connect it, the chat gets
     its fixed text at once and the session is not resumed for it
     (production 2026-12-11: such a session was woken for every text and each text ended "not delivered" after 60
     silent passes), and `/status` says the same (`inbound._judge`): the hub names neither a request nor a live pairing
     → `texts.NOT_CONNECTED` (reason `orchestrator_not_connected` without a row; `pairing_expired` with one: its
     pairing expired unapproved or unclaimed, and only the page asks for new keys); a live pairing without a row here
     (`pairing_without_row`) or another one than the row's (`pairing_mismatch`) → `texts.NOT_CONNECTED`: this device
     registered no such keys, never hands that pairing over (§17.1 step 4, `not_ours`) and never relays for it (§17.2),
     and it does not restore a row from the hub's word - the hub is untrusted and its device view carries no proof that
     this device registered the pairing; the cause, a registration whose answer was lost, is removed in §17.1 step 3;
     the row's own pairing `open` → `texts.NOT_APPROVED` (the connection waits for the owner's approval in the page
     "Orchestrator").
     A running one whose connection runs - a request that waits for keys (`orchestrator_connecting`),
     the row's pairing `confirmed` with its handover to come (`pairing_confirmed`, claimed within the hub's 120 s or
     closed and then answered) - or whose answer did not come is `held` with the log line `held ... reason=`
     (`hub_unreachable`, `hub_<code>`, `hub_response_invalid` for an answer that is no view of this session or a pairing
     without its ID or with another state, `no_runtime`); the row's pairing `active` goes on to the hand-over.
     When the
     hub named a live pairing that is not the row read before, the row is read again first: a registration whose answer
     came meanwhile writes it only then.
     A final text of a voice message or a file kept for the bot's pause goes at a later pass
     as its owed text, which logs its line once it went.
     A session waiting in its terminal (`prompt_delivering` without a prompt on
     its way, KONZEPT E-56: it started without a prompt) → `texts.FIRST_MESSAGE` at once (reason
     `waiting_in_terminal`; `/status` the same): its orchestrator cannot be connected before it runs (§17.1, the hub's
     `not_running`) and only a prompt of the web client makes it run; one whose first prompt is on its way - open in the
     runner's queue, or stored for its task within `deliver.HOLD_S` and not routed yet (`queue.unrouted_recent`, as a
     wake gives way to it) - is `held` with the reason `first_prompt_delivering`;
     starting or resuming (after a resume that went through, until its agent is ready), no running VM, or a guest
     without the change `ADR-706` (an older golden, no Telegram route; `guest_features.Change("ADR-706")`) → `held`;
     every hand-over is logged with its outcome (`handed_over ... event_id=`, `handover_refused ... error= cause=`, the
     guest's checked codes, never the text); running → the
     update is stored `delivering` with its event ID and handed to the guest (`POST
     /v1/sessions/{id}/orchestrator/telegram`, §17.3) with that ID as `prompt_id` - at the first hand-over a UUIDv7
     derived from the bot and the update, at every later one the stored ID (also after a new token of the same bot) (millisecond part the message's `date`, random part
     an HMAC-SHA-256 of the bot and update IDs under a key derived from the bot's token, `bot.prompt_key`: every
     device that holds the token derives the same, and nobody without it can guess it; another device after a new token,
     or this device after a record of another bot dropped the stored rows, derives another one, the residual risk of
     ADR-706 §4), whose agent tool signs it as a `prompt` of
     its own task with `channel: "telegram"` and that event ID once the hub names this task
     as `orchestrator` (the user's hosted orchestrator, ADR-763), this session as its newest main session and its `status.phase` as `running`,
     `connecting` or `paused`.
     `starting` and `waiting` are `orchestrator_starting` (`409 state_conflict` with that
     `detail.cause`): the runner keeps the update (`held`), as for any other `state_conflict`; any other phase is
     `not_orchestrator`: the guest answers `409 state_conflict` with `detail.cause` `not_orchestrator`, and the runner
     keeps the text and tells the chat the fixed "not running" text.
     A device
     never authors a prompt (`E3_prompt_by_device`).
   - The guest's answers: the prompt's `{event_id, ...}` → `accepted`; `409 id_conflict` with `detail.cause`
     `prompt_taken` (the hub holds the prompt: handed over before, by this device after a lost answer or by another
     device that served the bot) →
     `accepted` with that ID, nothing sent; a refusal `not_orchestrator` (`409
     state_conflict` with `detail.cause` `not_orchestrator`) → the fixed "not running" text at once; a `409
     state_conflict` without a cause or a `404 not_found` (its orchestrator is not claimed in the VM) → the hub is
     asked as above (`inbound._unclaimed`), and where waiting cannot claim it - the row's pairing expired unclaimed, or
     a live pairing that is not the row's - the fixed text goes at once; where the hub names the row's pairing `active`
     with its claim `missing` (`pairing.claim` of the device view: the hub's own measurement that the session's VM lost
     the claim after a move, which it restores, §17.7) → `texts.RECONNECTING` at once (reason `pairing_claim_missing`);
     an `active` pairing without that measurement (the first connection while the guest still claims, a claim that
     failed in the guest, a hub before the field), any other answer of the hub and any other `409 state_conflict` →
     `held` and offered again - the device does not decide that the VM was switched (ADR-820); `400 request_invalid` (no prompt was sent
     and this text never will be) → the fixed text that the message was not delivered; anything else - a timeout, an
     unreachable guest, `503 unavailable` - → `held` and handed over again at the next pass with the same event ID
     (the hub refuses a repeat: `prompt_taken` → `accepted`, so the text arrives at most once but for the residual risk of ADR-706 §4).
     An
     update found `delivering` after a restart of the daemon is handed over again the same way.
     Once any hand-over of an update had
     an unknown outcome (`unknown` on its row, also one found `delivering`), it never ends "not delivered" or
     "not passed on": `request_invalid` and its age settle it `uncertain`
     with the fixed "may not have arrived" text and nothing else; an account no longer linked settles it `uncertain`
     with no text, never counted `refused`.
     An update `held` for 60 passes (`inbound.MAX_HOLDS` x `bridge.HOLD_S`,
     about five minutes, without a word) is kept with `texts.KEPT`.
     The hold
     is the serving device's: while no main session of the orchestrator has a device (`hosted.channel`), nothing polls
     and Telegram keeps the update (at most 24 hours, Telegram's own limit) until a device serves it again.
4. Mirror (`telegram.mirror`, a pass every 2 s): every assistant text message of the served main session
   (`session.output` with text; tool calls and tool results are other kinds and never mirrored) goes at least once to every
   linked chat, in order - the answers to web prompts and the texts the orchestrator writes by itself as well.
   That a message reaches the chat by the timer of these passes and does not start one itself is a defect against [E-105](../KONZEPT.md#e-105).
   Only the fixed answer of a pass that found nothing (`mirror.NOTHING_NEW`, ADR-2807) goes to no chat.
   A chat
   gets the messages written from its `linked_at` on.
   The mirror sends only with the cached record whose version
   `getMe` confirmed (`telegram_poll.confirmed_version` and `record_id`), and a pass during the bot's pause (item 5)
   returns the remaining wait before it reads or sends anything.
   The gap rows of a chat are failed right before its
   gap text goes; while the pause holds they stay `pending`, and a `429` on the gap text puts them back to `pending` as
   they were.
   The text is read at send time from the session's local event
   drafts (`sync.outbox`), newest first until a message settled for every chat it is due to; after a pass that
   settled everything it read, the next pass reads only the numbered drafts above the outbox position taken before
   that pass's read (`sync.outbox.position`: the highest `origin_seq`, which a later commit always exceeds - its
   writer numbers it under the outbox lock it holds until the commit, also when its transaction began long before -,
   and the numbering, which every renumbering that moved an item counts up) and the drafts waiting in scope queues (`mirror.Mark`, in
   memory per owner and session), while no row of a linked chat is open, the linked chats are the same and the
   numbering has not changed, so a pass without new output decrypts no numbered draft and none committed later is
   skipped.
   `sync.outbox.prune` deletes the items the hub acknowledged whose `created_at` is older than
   one hour (`sync.outbox.RETAIN_S`), so a draft the hub took late can go as soon as it is acknowledged; it keeps the
   unacknowledged items and the newest item longer, so the mirror never reads a draft older than the `telegram_out`
   rows are kept (`store.OUT_RETAIN_S` less `MARGIN`): a message whose row was dropped is never sent again, also not
   after a restart, which reads from the session's start, and a draft older than that counts as gone in this item and
   item 5 (a pending row of it is failed with the gap text).
   `telegram_out` holds only the message ID, the chat, the state and how many parts went out (stored after each
   part: a part whose sending was stored is never sent again; a crash between Telegram's answer and storing it sends
   that one part again, so each part goes at least once - Telegram has no idempotency key), and its rows are dropped after 7 days.
   A message whose draft is gone before it went out is not
   sent to Telegram (the web conversation stays the record).
   A row of a chat that is not final (`pending`) whose
   message is no longer among the drafts is marked `failed`, and that chat gets the fixed gap text once per gap: some
   answers could not be delivered there and are in the web.
   Where no row exists, no gap text can be sent and the web
   conversation is the only record: messages written while the bot was stopped (`token_revoked`, `mismatch`) and no
   row was created, and messages not yet sent when the main session moved to another device or was replaced by a
   newer one.
   Formatting (ADR-706 §11, the owner's order of 2026-12-10): a message goes as Telegram HTML rendered from the
   orchestrator's Markdown (`telegram.markup`, after OpenClaw and nanobot, MIT, their notices kept in the module): code
   kept out first (fenced blocks with their language, inline code), tables as aligned text in `<pre>`, everything
   escaped, then headings (bold), quotes (`<blockquote>`), links (only `http`, `https`, `tg`, `mailto`, `tel`; any
   other keeps its label), bold, italic, strikethrough and list items (`•`, indentation kept).
   Its parts (`markup.parts`)
   are cut like `split_text`, never inside a fenced code block (closed and opened again) or a tag (a part whose HTML is
   over 4096 units is cut again, smaller), and depend on the text alone.
   A part whose HTML Telegram refuses with `400`
   "can't parse entities" (`client.unparsable`) goes at once as written, without a parse mode (logged
   `mirror_unparsable`); every other answer as in item 5.
   Link previews stay off.
   Typing (ADR-706 §11): while the served session works on a turn (`prompt_delivering`, `working`), a pass that got
   past its checks sends `sendChatAction` `typing` to every linked chat after its messages (at once after a pass that
   delivered one: a message ends the indicator), and again when the next
   pass would come after Telegram stopped showing it (`mirror.TYPING_SHOWN_S` = 5 s, a fact of the protocol: every
   4 s at a pass every 2 s).
   It reads only the session's local state (no hub request), stops with the turn, with the
   row not served or its record not confirmed and when the device stops serving the owner; the bot's pause sends none,
   a `429` sets the pause, a `401` is `token_revoked`, any other failure is logged by its kind (`typing_failed`) and
   the next renewal tries again.
   Commands, receipts and reply context (ADR-706 §12): after the hub took its status, the poller sets the bot's
   command menu (`setMyCommands`: `/status`, `/help`, the default and German) once per record version and start of
   the owner's bridge (`bridge._command_menu`; a failure logged, a `429` the pause, a `401` `token_revoked`).
   A linked
   account's `/help` or `/status` alone (`inbound.command`) is answered with a fixed text and never handed over;
   `/status` reads the session's local state; a session waiting in its terminal without a prompt on its way answers the
   first-message text, and only for a paused or running session without a `runner.orchestrator` row, or with a
   `registered` one, it asks the hub once (`inbound._hub_word`) and answers the text a message would get where waiting
   cannot connect the orchestrator (not connected, waits for approval; §17.8 item 3, ADR-706 §4).
   A prompt, a voice message or a picture or file (ADR-908; each message of
   an album on its own) the guest took gets the receipt 👀 (`setMessageReaction`, `receipts.mark`); when the mirror delivers a message to that chat (not one blocked or failed) the marks until then are
   owed to come off (`receipts.answered`), and every pass takes off what is owed (`receipts.clear_owed`, also after a
   pass the pause ended); best effort, the marks in the daemon's memory.
   A text prompt that replies to a message carries
   the quoted part, or that message's text or caption, in one line before it (`inbound.with_reply`, cut at 4096
   characters; nothing for a forwarded message, and nothing for the caption of a picture or a file, ADR-908).
   A group's prompt (ADR-911 §2) keeps that line before each own text
   of the group, and its receipt goes on every message of the group, the first one first (`inbound._receipts`), also
   after the hub's `prompt_taken`.
5. Telegram's answers: `429` - to the poller, the mirror or a fixed text - pauses the whole bot for `retry_after`: none
   of them calls Telegram meanwhile (the client's shared pause, in memory, one per owner and bot); `401` → state
   `token_revoked` (a `401` the mirror got with a former record's token sets no state on the row of a newer record,
   `store.set_state` with `record`; a `401` on a fixed text keeps its update `held` as it was, a `401` on a gap text
   puts the chat's rows back to `pending`: nothing was delivered, it goes with the bot's next token; a `getUpdates`
   Telegram answered sets `ok` again only through `store.recovered`, never over a `token_revoked` or `mismatch` another
   path set meanwhile); `403` on a chat →
   that message `blocked` for that chat (counted `blocked`); `400` on a send → that message `failed` for that chat;
   `409` on a poll (another consumer of the token) → state `conflict` with backoff; a `409` whose description names a
   webhook (one set for the bot elsewhere) makes the poller delete the webhook once per owner and daemon start
   (`deleteWebhook`, the pending updates kept) and poll again at once, a webhook set again stays `conflict`; `5xx`, timeouts, an unreachable
   Telegram and answers of the wrong form → backoff (`unreachable` on a poll).
   A send that fails with `429`, `5xx`, a
   timeout or an unreachable Telegram stays `pending` and is retried with backoff until its draft is gone (item 4: then
   `failed` with the gap text); its later messages for that chat wait behind it, so the order holds.
   A send answered
   with the wrong form (`invalid`) or `409` (`conflict`) waits with the same backoff, but fails the message for that
   chat at its `MAX_ATTEMPTS`-th (8) attempt (`mirror.send`), without a gap text: that chat never gets the message,
   the web conversation is the record, and its later messages go on.
   `send_fixed`
   answers `sent`, `later` (`rate_limited`: not delivered, kept for a later pass) or `dropped` (any other failure, not
   tried again; a `403` counts a blocked chat); fixed texts are stored before they are sent, so each goes at most once
   and none is lost to a pause - but the end-to-end notice, recorded after the send, which a crash between Telegram's
   answer and its record sends again at the account's next link.
6. Status: `PUT /v1/device/telegram/{owner}` `{session_id, state, refused, blocked}`, with every state the record it
   belongs to (`record_id`, `record_version`: the row's, which for `ok` is `telegram_poll.confirmed_version`) and with
   `ok` also the `bot_id` `getMe` confirmed (`03-api.md` §6.1; the hub refuses a status of another record or another
   version with `409 version_conflict` whatever its state, and audits every change of the counters).
   Higher counters
   alone go to the hub at most once per `forms.COUNTER_WINDOW_S` (`bridge.outgoing`, held in the daemon's memory on
   the host's monotonic clock); in between every status, also `serving` before each poll, carries the counters last
   reported, and a new state, lower counters, a row not `served` and the first report after a start send them at once.
   The status goes when it
   changed since the last report, once after every start of the daemon and before every poll (item 1; an unchanged
   status writes nothing at the hub), never while `unchecked` (the hub's own state until a device reports, and again
   after a new record version of the same bot written by the owner or a link; a `CK` rotation keeps the state); for a
   retired owner only the poller's question every 30 s (item 1; a retired owner whose cached record is newer opens it
   and checks it with `getMe` first).
   No status is sent while the row belongs to another record or version than the
   cached one (`telegram_poll.record_version`, `record_id`), and `ok` only for the record version `getMe` confirmed
   (`telegram_poll.confirmed_version`), so neither the report after a start nor a retired
   owner's question claims a bot for a record not checked yet.
   A `403` (another session or device, or none) retires the
   owner on this device (item 1); a `404` (no record at the hub) retires nothing.
   The poller and the mirror send the
   statuses of one owner one at a time under the owner's lock, and each reads the row only inside it, so the hub gets
   them in the order their rows were read (an older state never after a newer one); an accept or a `403` is stored
   only while the row still names the session, record and record version the status was sent for (`store.reported`,
   `store.retire`), so a late answer for a former session never serves or retires the session `store.serve` put into
   the row meanwhile.
   `ok` claims the bot at the hub (not from the device of an ended newest main session, which takes
   no new claim; a held claim stays),
   `token_revoked` and `mismatch` release the claim (ADR-706 §2); a `409 id_conflict` (`bot_in_use`: another user's
   claim holds the bot) or a `400` (the hub's stored `bot_id` is not the confirmed bot) skips the poll like a `404`; a
   `409 version_conflict` (`record_outdated`: the hub holds a newer version or another record than the one `getMe`
   checked) ends `served` without retiring the owner and fetches the record at once (`cache.fetch`, a failure logged):
   the hub sends the writing device no change notice of its own write, so a link write the device never learned of
   (every answer lost, a cancellation or a crash after the hub stored it) is caught up this way; the next pass checks
   the newer version with `getMe` before it reports `ok` again (`getMe` must name the record's `bot_id` and a bot,
   `is_bot`; otherwise `mismatch`).
   A hub record of another ID at a lower version - a disconnect and a new connection
   whose `404` this device missed -, which the cache's version guard refuses, replaces the cached record
   (`_replaced`): read once, verified like every record and put in place with `cache.replace` only while the cached
   row still holds the record compared (compare-and-swap on the cached ID); its outcome is `REPLACED`, `KEPT` (the same
   record, or one that does not verify) or `LATER` (no sync runtime, nothing cached, a refusal of the hub or the
   network, or a cached record another path moved on meanwhile, which is never rolled back).
   A fetch the cache refuses
   and a `KEPT` are remembered for the row's record and version (`_refused_fetches`) and not tried again while the row
   names them, so a refusal that persists is audited once; `LATER` is tried again at the next refused status.
   When the
   bridge stops serving an owner (`Bridge.stop`) it forgets the version `getMe` confirmed in memory, the mark of the
   report after a start, the time the hub last took higher counters (`_counted`) and the remembered refused fetch
   (`_refused_fetches`), so a later start checks the token with `getMe` again, reports once at its first pass, holds
   no higher counters for a window of the former service and fetches once more; `Bridge.stop` and a retirement of the owner
   here also forget the owner's voice waits (also an owed text) and the albums answered (`inbound.forget`, ADR-835).
   A mirror pass that runs through resets the
   mirror's backoff.

The fixed texts (`telegram.texts`) are the only texts the platform itself sends to a chat, each in English, then
German, in one message, without personal data.
Only the texts that name a page carry an address: they end with the link of that page at the hub's address (`LINKS`,
`with_page`), the page "Orchestrator" (`VISIT`) unless named otherwise.
What reaches the orchestrator: only text and voice messages, pictures and files the user sends, and the text of messages
the user forwards (edited ones do not; `TEXT_ONLY`).
Of a picture or a file (ADR-908): too large (`ATTACHMENT_TOO_LARGE`), not fetched (`ATTACHMENT_NOT_FETCHED`), not
passed on (`ATTACHMENT_REFUSED`).
Of a message the orchestrator cannot take now (item 3): each says that it is kept for up to 23 hours and passed on by
itself, none asks to send it again.
With the link: the orchestrator is not running (`NOT_RUNNING`), is not connected (`NOT_CONNECTED`), its connection waits
for the owner's approval (`NOT_APPROVED`), or it waits for its first message in the web client (`FIRST_MESSAGE`).
With the link of the page "Billing" (`/settings#billing`, no organization's ID): it is paused because the organization's credit is used up (`NO_CREDIT`).
Without a link: it reconnects after a change of its machine (`RECONNECTING`), it cannot take the message right now
(`KEPT`), or the same and that later messages are kept without an answer (`KEPT_LAST`).
After 23 hours: the message was not passed on, with the link (`NOT_KEPT`).
The others: the end-to-end notice; the message may not have arrived - check the conversation in the web client
(`MAY_NOT_HAVE_ARRIVED`); the orchestrator cannot process the message in this form - write it as a new text message
(`NOT_DELIVERED`);
the gap text of item 4 - some answers could not be delivered here and are in the web client; the link failed -
request a new code (to the sender of the right code when the record could not be written); and the five texts of
ADR-835: files and pictures are not accepted yet (`FILES_NOT_YET`, since ADR-908 only from a guest without its
change), the voice
message is too large - Telegram lets the bot download at most 20 MB (`FILE_TOO_LARGE`), the voice message is too long -
at most 10 minutes are transcribed (`VOICE_TOO_LONG`), the voice message could not be transcribed
(`UNTRANSCRIBABLE`), and the voice message could not be fetched from Telegram - send it again (`NOT_FETCHED`).
The runner tables hold IDs, offsets, states and counters, never a token, a text, audio or a
transcript;
Telegram texts are ordinary task events with the task's retention.
The bridge adds no right: the profile `orchestrator` is unchanged (ADR-706 §8), the orchestrator's rights on the
hub are its user's (ADR-1528), the runner relays its requests unchanged, and a Telegram picture or file reaches the
orchestrator and goes on to the task it creates with `--attach`; `--file` stays refused in session mode.

## 18. Local sessions (removed from the runner; ADR-308 second revision; removed entirely by ADR-484)

A local session ran on its starter's own computer, which is no device: no runner followed it; the agent tool's
bridge did, and ADR-484 removed the local session altogether (migration `0076_local_sessions_removed`).
The runner
area `agent_runner/localsessions/` and the device-state section `local_sessions` are gone.
The first version (a runner area that adopted the tmux sessions
of the own Mac enrolled as an org device) is described in ADR-308 and in the history of this file; hub migration
0065 ends the local sessions it left.

