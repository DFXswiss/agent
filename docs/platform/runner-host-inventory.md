# The macOS of a runner device: inventory and moves

Status: working basis, 2026-12-22, read at `develop` 5c5a013; the states of the work packages and of the work elsewhere read again on 2026-12-23 at `develop` 614fd22 and on 2026-12-24 at `develop` 0081b9a, ML-15 and the switches at `develop` 6be630f; the state below, ML-06, ML-15, ML-18 and the switches read again on 2026-12-27 at `develop` 7d69364.
Defect a of ML-15 read again on 2026-12-27 at `develop` 17e2d3b.
ML-05 and ML-06 read again on 2026-12-27 at `develop` 8fada99, ML-05 once more at `develop` 2ed0221.
ML-15 read again on 2026-12-27 at `develop` 1dcddca, ML-17 at `develop` 2ed0221.
Owner's rule [E-96](KONZEPT.md#e-96) (2026-12-22, [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)): on the macOS of a runner device runs at most one very small program that starts, stops and deletes Lima VMs for the hub.
All other agent logic runs on the hub wherever possible and inside a Lima VM where it must be on the device, never on macOS; the worst case of a failure is one blocked VM.
This inventory lists everything the platform runs or changes on the macOS of a runner device today, read from the code: processes and daemons, databases, accounts, packet filter, sudo rules, volumes, files, periodic jobs, and every place where code on the host looks up a user or a group or starts a process.
Each item names where to verify it (path below `src/agent_runner` unless the path says otherwise, with the function or constant) and its target: the hub, inside a Lima VM, or the launcher of ADR-2020 section 3.
It is the counterpart of [runner-logic-inventory.md](runner-logic-inventory.md) (decisions, E-76) and [runner-coordination-inventory.md](runner-coordination-inventory.md) (coordination, E-88) for the operating system of the device; where those inventories hold the item already, this one names their package instead of repeating it.

## Targets

- `launcher`: one of the functions of the launcher (ADR-2020 section 3): start, stop or delete a Lima VM, or report.
- `in VM`: runs inside a Lima VM, the VM of the session or the work it belongs to (ADR-2020 D-2020-5).
- `hub`: runs on the hub; for content the hub must not read, at the central executor of ADR-538.
- `removed`: has no successor; the function ends with the item.
- `install`: done once by the installation of the launcher, never by a process at run time.
- `owner`: waits for an open decision of ADR-2020 section 9.

## Processes and daemons

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Runner daemon | `service.py` `plist_data`, `install/daemons.py` `runner_plist` | LaunchDaemon `swiss.dfx.agent-runner`, Python 3.12, about 49 processes | removed (ML-12) |
| Daemon tasks of the runner | `<area>/tasks.py:TASKS`, `supervisor.py` | 46 asyncio tasks in the runner process: 38 of `execution.json`, 8 of P8 to P12 | by class, next rows |
| Tasks of class `execution:VM` | runner-coordination-inventory.md, "Daemon tasks" | `vm-pool`, `vm-idle`, `vm-class`, `mac`, `workvm` and `workvm_` with `guard`, `health`, `disk`, `placed`, `proof` | launcher (start, stop, delete, report); choices hub (WP-01, WP-03, WP-05) |
| Tasks of class `execution:session` | runner-coordination-inventory.md, "Daemon tasks" | `operations`, `prompts`, `guestlink`, `subagents`, `agent_liveness`, `model_fallback`, `usage_merge` | in VM (guest) and hub (ML-06, ML-11) |
| Tasks of class `execution:support` | `tests/platform/runner_coordination/execution.json` | 17 tasks: `sync`, `ws`, `inbox`, `metrics`, `self-check`, `github_fix_orders` and more | launcher report (load, capacity, health); the rest hub |
| Tasks of class `credential` | `tests/platform/runner_coordination/execution.json` | `operator_subscriptions`, `quota`, `model_relay`, `dfx_keys` | hub (central executor, ADR-538 P5 to P7) |
| Coordination tasks of P8 to P11a | `tests/platform/runner_coordination/P8.json` to `P11a.json` | `contexts` (P8), `github_pr_watch` (P9), `github_approval_gate` (P10), `ci` (P11a) | hub (P8 to P11a) |
| Coordination tasks of P12 | `tests/platform/runner_coordination/P12.json` | `github_budgets`, `github_events`, `github_operator_users`, `telegram` | hub (P12) |
| Maintenance daemon | `install/daemons.py` `maintenance_plist`, `install/root.py` `maintain` | LaunchDaemon `swiss.dfx.agent-runner.maintenance`, root, every 15 minutes | removed; updates by the release (ADR-2020 section 5) |
| Updates of an own device | `install/update.py` | root downloads, `installer -pkg`, store clone, way back | removed; owner for own devices (O-2020-4) |
| Update service | `scripts/release/self_update.py`, installed by `scripts/release/runner_update.py` `update_service` | LaunchDaemon `swiss.dfx.agent-runner.update`, root, once a minute, ends at once without an order | stays: the owner's exception of 2026-12-25 (E-96 point 5, ADR-1821 section 14) |
| Watcher of the packet filter | `workvm/firewall.py` `watch_script`, `DAEMON_LABEL` | LaunchDaemon `swiss.dfx.agent-runner.pf`, root, every 2 seconds | owner (O-2020-2); target: no process |
| CI controller | `ci/install.py` `LABEL`, `ci/controller.py` | LaunchDaemon `swiss.dfx.agent-ci` on a pool device | hub (P11a, P11b, ADR-538 P4) |
| Lima host agents | `vm/lima.py` | one `limactl hostagent` per running VM, as the runner or a slot account | launcher's account, one per VM (L2) |
| Short `limactl` calls | `vm/lima.py`, `workvm/shell.py` `SlotCommand` | per VM call, through `sudo -n -u <slot account>` for work VMs | launcher, at most 4 at a time (L2) |
| PostgreSQL cluster | `store/cluster.py` `ensure_device_cluster`, `start_store` | `pg_ctl`, `initdb`, `postgres` processes under the runner's home | removed (D-2020-3); data hub or in VM |
| Guest control channel | `guestlink/client.py` | HTTP over the socket Lima forwards from each guest | in VM: the guest speaks to the hub (ML-06) |
| Commands in a work VM | `workvm/shell.py` `VmShell` | `limactl shell` through `sudo -u <slot account>` | in VM: the guest takes its jobs from the hub (ML-06) |
| Image builds on the device | `vm/golden.py` `build`, `workvm/image.py` `Builder` | build VMs and stopped image instances in the runner's Lima home | hub orders a build VM; launcher fetches by digest (ML-05) |
| Login programs on the host | `install/hosttools.py`, `login/` | Claude Code, the second program, Playwright with Chromium | hub (central executor, ADR-538) |
| Host profiler | `profiling/install.py` `ensure`, `profiling/host.py` | py-spy, its wrapper, run by root through `sudo -n` | removed (D-2020-10) |
| Controller of dedicated Macs | `mac/` | SSH to the Macs, the MDM connector | hub (WP-05), owner (O-2020-4) |
| Telegram bridge | `telegram/` | bot token in memory, calls to Telegram | hub (P12, WP-34) |
| Release step | `scripts/release/runner_update.py` | root through the operator's `sudo -n`, bare clone, worktrees, `.venv` | install: replaces the launcher's binary (ADR-2020 section 5) |

## Databases

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| The runner's store | `store/cluster.py`, `store/migrate.py`, `store/pool.py` | database `agent_runner` in the cluster under `$AGENT_RUNNER_HOME/pg` | removed (D-2020-3) |
| Its synchronization | `sync/`, the outbox of 05-runner.md section 2.3 | the store's rows pushed to the hub | in VM: each VM's own journal (D-2020-4) |
| Its password file | `store/cluster.py`, `pg/pgpass` | 0600 below the runner's home | removed |
| Store clone of an update | `install/update.py` | APFS clone of the store during an update | removed |

## Accounts and groups

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Runner account | `service.py` `install`, runbook runner-installation.md section 1 | one unprivileged account that owns the Lima instances | install: one fixed launcher account (L6) |
| Owner account of an own device | `install/owner.py` | the runner runs as the Mac's owner | owner (O-2020-4) |
| Slot accounts | `workvm/accounts.py` `create_commands`, `slot_accounts` | `<prefix>wvm00` and up, at most 250, `dscl` records | removed (L6); boundary owner (O-2020-2) |
| Slot group | `workvm/accounts.py` `group_name`, `group_commands` | `<prefix>workvm`, primary group of the slots | removed |
| Retired slot accounts | `workvm/cli.py` `_stop_slots`, 13-work-vm.md section 6.2 | kept, with block-all rules in the anchor | removed |
| CI account | `ci/install.py` `ACCOUNT` | `agentci`, its base `/var/agent-ci` | removed with P11a and P11b |

## Packet filter

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Anchor | `workvm/firewall.py` `ANCHOR`, `render` | `com.apple/000.agent.workvm`, rules per slot account | owner (O-2020-2); one anchor by interface, install |
| Anchor files | `workvm/firewall.py` `ANCHOR_PATH`, `ANCHOR_UP_PATH`, `WATCH_PATH` | `/etc/pf.anchors/agent.workvm` and three siblings | owner (O-2020-2) |
| Watcher state and lock | `workvm/firewall.py` `STATE_PATH`, `LOCK_PATH` | `/var/run/agent.workvm.state`, `/var/run/agent.workvm.lock` | removed |
| Boundary check | `workvm/firewall.py` `check`, `READ_COMMANDS` | six `pfctl` reads as root through `sudo -n`, every minute | removed; launcher reports a missing boundary only |
| Egress client | operator, 13-work-vm.md section 6.3 | the Cloudflare client and `warp-cli` | owner (O-2020-1, O-2020-2) |

## Sudo rules and wrappers

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Work VM sudo rule | `workvm/accounts.py` `SUDOERS_PATH`, `sudoers` | `/etc/sudoers.d/agent-runner-workvm` | removed (L6) |
| `limactl` wrapper | `workvm/accounts.py` `WRAPPER_PATH`, `wrapper_script` | `/usr/local/libexec/agent-runner-workvm-limactl`, root-owned | removed |
| Profiler sudo rule | `profiling/install.py` `RULE_PATH` | `/etc/sudoers.d/agent-runner-profile` | removed |
| Profiler wrapper | `profiling/host.py` `LIBEXEC`, `WRAPPER` | `/usr/local/libexec/agent-runner-profile/` | removed |
| Administrator step | `install/admin.py` `SUDO` | `sudo -n` or one dialog for install and removal | install, once |

## Volumes, quotas and mounts

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| VM volume | `workvm/accounts.py` `VOLUME_NAME`, `HOME_ROOT`, `apfs_volume_commands` | APFS volume `AgentWorkVM` at `/var/agent-workvm` | install: the volume of the launcher's Lima home |
| Mount at boot | `workvm/volume.py` `repair` | `/etc/fstab` entry by UUID | install |
| Remount at run time | `workvm/volume.py`, 13-work-vm.md section 6.1 | the runner remounts through `sudo diskutil` | removed; launcher reports the volume missing (statfs) |
| Quota move | `workvm/unquota.py` | moves the homes off a volume with a quota | removed with the slot homes |

## Files and directories

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Runner home | `config.py` `DEFAULT_HOME_RELATIVE`, 05-runner.md section 1.4 | `device.json`, `keys/`, `pg/`, `golden/`, `log/`, `tmp/` | device key: launcher; the rest removed |
| Lima homes | `vm/lima.py`, `workvm/accounts.py` | the runner's `~/.lima` and one per slot below `/var/agent-workvm` | install: one Lima home of the launcher's account |
| Payload of an own device | `install/layout.py` `Layout.payload` | `/Library/Application Support/DFXAgentRunner` with Python | owner (O-2020-4) |
| Update service | `scripts/release/runner_update.py` `UPDATE_BASE` | its script, settings and results, a clone, its own Python (69 MB, one build) | stays with the service (E-96 point 5) |
| Release layout | `scripts/release/runner_update.py` `RELEASE_BASE` | bare clone, worktrees, `.venv` per release | removed; one signed binary |
| LaunchDaemon plists | `install/layout.py`, `ci/install.py` `PLIST` | five plists in `/Library/LaunchDaemons` | install: one plist of the launcher |
| launchd limit key of HOT-61 | `service.py` `plist_data`, `install/daemons.py` `runner_plist` | `SoftResourceLimits.NumberOfFiles` of the runner | removed (ML-02, #2031); a removed risk, below |
| Host prerequisites | runbook runner-installation.md section 1 | Python 3.12, PostgreSQL binaries, Node.js with npm, the repository | removed; Lima stays, pinned |
| Logs | `service.py`, `install/daemons.py` | `runner.out.log`, `runner.err.log`, `maintenance.log`, unbounded | launcher: one log of fixed size (L9) |

The base state of the VMs (rule [E-96](KONZEPT.md#e-96), amendment of 2026-12-26) is what a device holds before a VM starts and keeps after it ended:

| Boot image | Kept | Size on the device |
|---|---|---|
| Golden, for session VMs | one, a stopped instance in the runner's Lima home; an older one only while a VM still names it | at most 15 GiB (`images/golden.yaml` `disk`); the written size is not measured on its own yet |
| Work image, for every other VM | one, the exported disk `/private/var/agent-workvm/images/<image>.img` | at most 15 GiB (`images/workvm.yaml` `disk`); 6 GiB written, measured on 2026-12-26 |

So the boot images take at most 30 GiB, however many VMs ran.
An image built before 2026-12-19 may be larger until the device builds the next one.
macOS, Lima, today's runner and its update service are the rest of the base state; the measured run of [device-state.md](runbooks/device-state.md) states their size.

The launchd limit key is a removed risk, not only a removed file entry.
launchd.plist(5) documents that `NumberOfFiles` and `NumberOfProcesses` of `SoftResourceLimits` or `HardResourceLimits` in a system daemon also set `kern.maxfiles`, `kern.maxfilesperproc`, `kern.maxproc` and `kern.maxprocperuid` for the whole machine.
The runner's plist carried `SoftResourceLimits.NumberOfFiles` since HOT-61, so by that reading every device installed since then may run with a machine-wide cap of open files for every process, root included.
On the device of the stall of 2026-12-21 (UTC) it did not after the reboot: with the key still in the plist, `kern.maxfiles` was 245760, so the candidate is not supported for that stall, though not refuted ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), Context, "What the device data prove").
Pull request #2031 (ML-02, merged, `develop` 3f911fe) removes every launchd limit key of the platform's plists and lets each daemon lower its own limits with `setrlimit` at its start; no plist of the launcher carries one either (ADR-2020 D-2020-12).

## What a test run puts on a device

Read on 2027-01-02 for step 2 of [ADR-5898](adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (rule [E-112](KONZEPT.md#e-112)).
"Stayed" names the paths on which the item outlived its run before that step; since then `workvm/runremains.py` removes it in the next round of the daemon task `workvm` ([13-work-vm.md](spec/13-work-vm.md) section 12.2f).
The items go with the runner (ML-12).

| Item | Where | Removed by | Stayed |
|---|---|---|---|
| VM: instance, disk, slot, sockets and logs of its Lima directory | `workvm/testrun.py`, `runplace/target.py`, `workvm/manager.py` `delete` | the end of the run or attempt; `sweep` repeats a deletion that Lima refused | until the next restart when the deletion failed before the row was marked `deleting`, and for an attempt taken up after a restart whose result was kept already |
| Scratch directory: exported workspace, bundle, mirror of the output, collected files | `<runner home>/tmp/test-run-*`, `bulkio.py` `scratch_dir` | the end of the run; the start of the daemon empties `tmp` | until the next start when the removal failed, which nothing reported |
| Kept files of an operation: workspace, snapshot, begin, tail, result, lost run | `<runner home>/run-files/<task>.<operation>.*`, `workvm/runkeep.py` | the round after the operation ended, and the task's wipe | no path found |
| Record of a placed attempt | `<runner home>/run-files/<task>.<attempt>.placed`, `workvm/runkeep.py` | the end of the attempt | until the next start when the removal failed |
| Sealed parts of a placed attempt's files | `<runner home>/run-files/<attempt>.<task>.parts`, `runplace/target.py` | the drop of the attempt's result; one sweep per start | until the next start when the removal failed or the transfer broke off |
| Sealed result of a placed attempt | `runner.placed_result`, `runplace/target.py` | the source that took it, or the hub's time for it | until the next start when its drop failed |
| Archive of result files and its row | `<runner home>/run-files/<task>.<run>.tar`, `runner.test_run_files`, `workvm/resultfiles.py` | `kept_until` (ADR-2488), and the task's wipe | kept on purpose until `kept_until`; a file without its row stayed |
| Row of the run | `runner.test_run`, `workvm/testrun.py` | nothing | always; `running` until the next restart when the end of the run failed |
| Row of the VM | `runner.workvm`, `workvm/records.py` | nothing | always, `deleted`: bookkeeping without output or file, not counted |

A cache of its own, a socket outside the VM's Lima directory and a log file of its own were not found: a run's VM starts from the work image every VM shares, and the runner writes its lines into its own log.

## Periodic jobs

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Maintenance round | `install/daemons.py` `MAINTENANCE_INTERVAL_S` | every 900 seconds, root | removed |
| Watcher round | `workvm/firewall.py` `WATCH_SECONDS` | every 2 seconds, root, starts `pfctl`, `warp-cli`, `route`, `pkill` | owner (O-2020-2); target none |
| Work VM round | `workvm/tasks.py` `INTERVAL`, `run_workvm` | every 60 s and after a pool assignment: volume, idle, pressure, slot, sweep, pool | hub decides; launcher start, stop, delete, report |
| Boundary check of the runner | `workvm/manager.py` `guard_pass`, `workvm/tasks.py` `run_workvm_guard` | every minute, six `pfctl` reads through `sudo -n` | removed |
| Work VM health | `workvm/tasks.py` `HEALTH_INTERVAL`, `WorkVms.health_pass` | every 30 s one `limactl shell` per running work VM through `sudo -n -u` | in VM: the guest reports to the hub (ML-06) |
| Work VM disk | `workvm/tasks.py` `DISK_INTERVAL`, `service.SlotAllocations.refresh` | every 15 s per slot `sudo -n -u <slot account>`, the wrapper and `du` | launcher report by `fstatat` of each VM disk (ADR-2020 section 3, no process) |
| Placed work VMs | `workvm/tasks.py` `run_workvm_placed`, `placed_source.PlacedSource.settle` | every 60 s one hub poll per session's work VM on another device and one list of those it holds, no process (ML-18) | hub decides; the record of the VM goes with its session |
| Test run poll | `workvm/testrun.py` `POLL_SECONDS` | every 5 s per running test run one `limactl shell` through `sudo -n -u` | in VM: the guest reports to the hub (ML-06) |
| CI check poll | `ci/area.py` `POLL_S`, `_execute` (`jobs.wait_argv` through `shell_for(vm)`) | every 5 s per running CI check one `limactl shell` through `sudo -n -u` | in VM: the guest reports (ML-06); ML-20 placed the check on any device with room, the poll runs on that device |
| VM pool, health and idle | `vm/tasks.py` `POOL_INTERVAL_S`, `HEALTH_INTERVAL_S`, `IDLE_INTERVAL_S` | pool pass every 60 s, health every 5 s, idle stop every 60 s, each with `limactl` | hub decides (WP-01, WP-03); launcher carries out |
| Golden clean-up | `vm/golden_cleanup.py` `INTERVAL_S` | at most every 600 s in `vm-pool`, `limactl delete` per retired golden | hub orders the delete (ML-05) |
| Golden switch | `vm/golden_switch.py`, inside the `vm-pool` pass | no period of its own; its decisions are VM-32 to VM-35 of runner-logic-inventory.md | hub, by those items' packages |
| Class look | `vm/device_class.py` `INTERVAL_S` | every 15 s, restarts the runner on a new class | removed: each start order names its size |
| Self-check | `selfcheck/check.py` `PROBE_S`, `TRUE` | every 15 s, starts `/usr/bin/true` to probe process creation | launcher health by its own counters (L2, L3) |
| CPU sample of the admission | `admission.py` `CPU_SAMPLE_S`, `TOP_ARGV` | `top -l 2` at most every 5 s while a start or the heartbeat asks | launcher report by `host_statistics` (ADR-2020 section 3, no process) |
| Dedicated Macs round | `mac/tasks.py` `INTERVAL` | every 30 s, idle and erase passes over SSH | hub (WP-05), owner (O-2020-4) |
| Metrics sampler | `metrics/tasks.py` `INTERVAL_S`, `metrics/probes.py` | every 15 seconds, `top` twice, `vm_stat`, `df`, `netstat`, `sysctl`, `lsof`, `ps`, `nettop` | launcher report by `sysctl` and `host_statistics` (ADR-2020 section 3, no process) |
| Volume look | `workvm/manager.py` `VOLUME_POLL`, `volume_pass`, 13-work-vm.md section 6.1 | every minute, every 10 seconds while away, `diskutil list` | launcher report (statfs, no process) |
| Supervisor rounds | `supervisor.py`, the 44 tasks | their own periods inside the runner | by class (Processes and daemons) |
| Heartbeat | `sync/`, E-71 | every 15 seconds with the load | launcher report (section 3 point 4) |
| Health wait of the release step | `scripts/release/runner_update.py` `HEALTH_POLL_S` | every 5 s during a release, root | install: the release's device step (ADR-2020 section 5) |

Every other period the grep below finds (merged develop 042e8bc), with whether its round starts a process on macOS; "no" means its module calls no `subprocess`, `spawner` or `shell_for`, and all go with the runner (ML-12):

| Constant | Where | Period | Starts a process |
|---|---|---|---|
| `POLL_S` | `assignments/tasks.py` | 2 s | no; asks the hub |
| `POLL_S` | `contexts/tasks.py` | 15 s | no; the `multiprocessing` workers of `contexts/offload.py` start once |
| `POLL_S` | `dfxkeys/issuer.py` | 60 s | no |
| `PERIOD_S` | `github/budgets.py` | 10 s | no |
| `PERIOD_S` | `inbox/pull.py` | 30 s | no |
| `QUEUE_POLL` | `mac/manager.py` | 5 s | no in the poll; the passes use SSH to the Macs (`shell_for(box)`) |
| `MEMORY_EVERY_S` | `metrics/loopwatch.py` | 5 s | no; `getrusage` |
| `PERIOD_S`, `WAITING_EVERY_S` | `operations/pipeline.py` | 5 s, 60 s | no in the round; an operation it runs may |
| `PERIOD_S` | `prompts/deliver.py` | 5 s | no; HTTP over the socket Lima forwards |
| `POLL_S` | `quota/reader.py` | 900 s | no |
| `PERIOD_S` | `reconcile/engine.py` | 30 s | no in the engine; a step may call `limactl` through its area |
| `REFRESH_INTERVAL_S` | `requests/service.py` | 2 s | no in the refresh; a request's handler may |
| `INTERVAL_S` | `retention/tasks.py` | 600 s | no |
| `POLL_S` | `sessions/service.py` | 5 s | no |
| `PROBE_EVERY_S` | `sync/http.py` | 60 s | no |
| `IDLE_POLL_S`, `MIN_INTERVAL_S` | `sync/push.py` | 5 s, 0.1 s | no |
| `TICK_SECONDS` | `workvm/lifetime.py` | 5 s | only at a VM's end of life, its deletion with `limactl` |
| `QUEUE_POLL` | `workvm/manager.py` | 2 s | no in the poll; a start it admits does |
| `KEEPALIVE_SECONDS` | `workvm/browser_live.py` | 10 s per live view | no; the live view's one `limactl shell` stays open |
| `CHECK_SECONDS` | `vnc/requests.py` | 5 s per open screen | no |
| `POLL_SECONDS` | `terminal/requests.py` | 1 s per open terminal | no; its `ssh` and `tmux` start once per attach |
| `POLL_TIMEOUT_S` | `telegram/bridge.py` | a long poll of 25 s | no |

The grep also finds constants that are no period of the daemon:

- Waits of one call or one flow, first part: `HEALTH_POLL_S` of `install/update.py`, the `*_POLLS` and `*_POLL_S` of `install/root.py` and `workvm/firewall.py`, `LOCK_POLL_S`, `DUPLICATE_POLL_S`, `READY_POLL_S`, `URL_POLL`, `DFU_POLL`, `WAIT_POLL_S`, `DURABLE_POLL_S` and `_EXIT_POLL_S`.
- Waits of one call or one flow, second part: the `POLL_S` of `ci/setup.py`, `operations/cli.py`, `model/ordered.py` and `model/relay.py`, `POLL_SECONDS` of `mail/executors.py`, `POLL_SECONDS` of `workvm/firewall.py` (the 1 s spacing of its wait, also serving `ci.install`), and `HEALTH_POLL_S` and `SELFTEST_POLL_S` of `vm/golden.py` and `vm/pool.py`.
- Bounds, first part: `TIMEOUT_SECONDS`, `WINDOW_SECONDS`, `JWT_DEFAULT_SECONDS`, the intervals of `github/device_flow.py`, `SWITCH_INTERVAL_S`, `FUTURE_SECONDS`, `MAX_SPAN_SECONDS`, `RECENT_SECONDS`, `TAKEOVER_SECONDS`, `STOP_SECONDS`, `*_FAILOVER_SECONDS`, `POLL_MARGIN_S`, `MAX_POLL_TIMEOUT_S`, `VOICE_MAX_SECONDS` and `POLL_OPTIONS_MAX`.
- Bounds, second part: `GRACE_SECONDS`, `WAKE_SECONDS`, `HOST_KEY_SECONDS`, `IDLE_SECONDS`, `PAIR_SECONDS`, `MARGIN_SECONDS`, `GIVE_UP_SECONDS`, `CLIENT_SECONDS`, `STATE_FRESH_SECONDS`, `MAX_INTERVAL_MS`, `CANCEL_GRACE_SECONDS`, `UNCLAIMED_SECONDS`, `START_JOIN_SECONDS`, `UNRESPONSIVE_SECONDS`, `SLOW_QUEUE_SECONDS`, `READY_SECONDS` and `LOST_SECONDS`.
Found with `grep -rnE '^[A-Z_]*(INTERVAL|POLL|EVERY|PERIOD|SECONDS)[A-Z_]* *(: *[a-z]+ *)?= *[0-9.]+' src/agent_runner scripts/release` and a read of the loop of every daemon task, which adds `selfcheck/check.py` `PROBE_S` and `admission.py` `CPU_SAMPLE_S`.
Constants of one call's wait or deadline (`*_POLLS`, `UNLOAD_POLL_S`, `HEALTH_POLL_S` of an own device's update) are no period of their own.

## Directory lookups on the host

Every place where code that runs on macOS looks up a user or a group, directly or by a process that does.
`sudo` resolves the calling account and its groups to match its rules on every call, also a plain `sudo -n` without `-u`, and `chown` and `install -o` resolve every name they are given.
Pull request #2019 (merged, `develop` c693dfc) removes the ones of the runtime per VM call first (ML-01); the target of every row is that it is gone with its module.
Found with `grep -rnE 'sudo|SUDO|chown|install.*-o|pgrep|pkill|getpw|getgr|getgrouplist|getpass|expanduser|/usr/bin/id|dscl' src/agent_runner scripts/release`; a `sudo` inside a VM (after `limactl shell`, or the `HELPER` of a guest) is not on macOS and not listed.

| Item | Where | Lookup | Target |
|---|---|---|---|
| Account of the runner | `host.py` `lookup_account` | `pwd.getpwnam` | removed |
| Groups of the runner | `host.py` `account_groups` (line 86) | `grp.getgrgid`, `os.getgrouplist` | removed |
| Current user | `host.py` `Host.user` (default) | `getpass.getuser` | removed |
| A home without `HOME` | `config.py` (line 564), `metrics/device.py` `lima_home` (line 35) | `os.path.expanduser` reads `pwd` when `HOME` is unset | removed |
| Boundary status | `workvm/service.py` `boundary_status` | `/usr/bin/id -u <account>` | removed (ML-01 first) |
| Slots installed | `workvm/service.py` `installed` | `/usr/bin/id -u <slot account>` | removed (ML-01 first) |
| Account of a UID | `workvm/service.py` `_account_of` | `pwd.getpwuid` | removed (ML-01 first) |
| Every work VM call | `workvm/shell.py` `SlotCommand.prefix` | `sudo -n -u <slot account>` resolves the account | removed (L6) |
| The wrapper per `limactl` call | `workvm/accounts.py` `wrapper_script` (line 270) | `/usr/bin/id -un`; #2019 makes it a numeric `id -u` compare | removed (L6) |
| Boundary reads every minute | `workvm/firewall.py` `sudo_run` (line 678), from `workvm/service.py` (line 367) | `sudo -n` of the six `READ_COMMANDS` | removed (ML-07, L6) |
| The same reads by hand | `workvm/cli.py` `_boundary` (line 268), for `firewall check` and `status` | `sudo -n` of the six `READ_COMMANDS` | removed |
| Remount of the volume | `workvm/volume.py` `keep_in_place` (line 232) | `sudo -n diskutil unmount` and `mount` | removed; launcher reports the volume (statfs) |
| Busy slots of the quota move | `workvm/unquota.py` `running` (line 494) | `pgrep -l -u <slot account>` per slot | removed with the slot homes |
| Profiler | `profiling/host.py` `command` (line 36) | `sudo -n <wrapper>` | removed (D-2020-10) |
| Administrator step | `install/admin.py` `direct_argv` (line 106) | `sudo -n` of the install script | install, once |
| Release step | `scripts/release/runner_update.py` (lines 336, 582, 1740) | `pwd.getpwnam`, `sudo -u <runner account> -H`, `sudo -u <administrator> -H` | install: one binary as root, no account switch |
| Watcher kill of the slots | `workvm/firewall.py` `watch_script` (lines 449, 474) | `pkill -KILL -u <account>` per slot, every 2 s while the hook or order is lost | ML-07, owner (O-2020-2) |
| Owners at install | `workvm/accounts.py` `create_commands` (lines 176 to 180), `workvm/cli.py` (line 509) | `install -o <account> -g <group>`, `chown <account>` by name | removed (L6) |
| Root owner by name | `workvm/accounts.py` (line 386), `workvm/unquota.py` (line 799), `install/admin.py` (line 41) | `chown root:wheel` | install by numeric IDs (`0:0`), or removed with its module |
| Uninstall as root | `lifecycle.py` `_uninstall_as_root` (line 462) | `sudo -u <account>` with `env -i` | removed |
| Install of work VMs | `workvm/cli.py` `_uid`, `_ids`, `_group_gid` | `id -u`, `dscl` reads | removed |
| Stop of slot processes | `workvm/cli.py` `_stop_slots` | `pkill -u <account>` | removed |
| Owner of an own device | `install/owner.py` `DSCL`, `install/runnerctl.py` | `dscl`, `sudo -u <owner>` | owner (O-2020-4) |
| Restore of a dedicated Mac | `mac/restore.py` (line 102) | `sudo -n macvdmtool dfu` on the controller | owner (O-2020-4) |
| CI account | `ci/install.py` `DSCL` | `dscl` reads and writes | removed with P11a and P11b |
| Login profile | `login/profile.py` `install_steps` | `sudo -u <user> -H` | hub (central executor) |
| Login container group | `login/container.py` `own_account` | `grp.getgrgid` | central executor's Linux host only, no runner device |

## Process starts on the host

- Most helpers of the running runner start through `spawner.py` (`posix_spawn`, never `fork`).
- The starts that stay on `subprocess` and `fork` (the docstring of `spawner.py`, lines 36 to 41): `vm/tasks.py` `start_build`, `login/pty.py`, `contexts/offload.py` and `github/gitwhole.py` (the workers of `multiprocessing`), the cluster's `initdb`, start and stop (`store/cluster.py`, `agent_cli.pg`) and the Playwright driver (`login/sandbox.py`).
- Count at 5c5a013: 46 lines in 28 modules, with `grep -rEn 'subprocess\.(run|Popen|check_output|check_call|call)\(|create_subprocess_exec\(|spawner\.(run|spawn|popen|start)[a-z_]*\(' --include=*.py src/agent_runner` (`grep -rEl` for the modules).
- The modules, first part: `admission.py`, `central/external.py`, `dfxdebug/hardware_key.py`, `doctor/checks.py`, `hardware.py`, `host.py`, `install/root.py`, `install/system.py`, `login/container.py`, `login/profile.py`, `login/pty.py`, `mac/box.py`, `mac/cli.py`, `mac/restore.py`.
- The modules, second part: `metrics/probes.py`, `profiling/host.py`, `selfcheck/check.py`, `spawner.py`, `store/cluster.py`, `terminal/requests.py`, `vm/golden.py`, `vm/lima.py`, `vm/tasks.py`, `workvm/browser_live.py`, `workvm/cli.py`, `workvm/service.py`, `workvm/shell.py`, `workvm/volume.py`.
- Modules that start a process only through such a helper (an injected `run`, `Host` or `System`) are not in that count; the programs list covers them.
- The programs they start on macOS, first part: `limactl`, `sudo`, `ssh`, `ssh-keygen`, `tmux`, `launchctl`, `pg_ctl`, `initdb`, `diskutil`, `pfctl`, `id`, `dscl`, `pkill`, `visudo`, `installer`, `pkgutil`, `cp`, `du`, `stat`, `lsof`, `pgrep`, `ps`, `top`, `vm_stat`, `df`, `netstat`, `sysctl`, `nettop`.
- The programs they start on macOS, second part: `system_profiler`, `sw_vers`, `osascript`, `tmutil`, `sfltool`, `logger`, `nc`, `cfgutil`, `macvdmtool`, `true`, `chown`, `chmod`, `mkdir`, `mv`, `rm`, `rmdir`, `install`, `touch`, `sh`, `env`, `git`, `npm` and the login programs.
- Where the less obvious ones start, first part: `top` in `admission.py`, `system_profiler` in `hardware.py`, `sw_vers` in `install/preflight.py`, `ssh-keygen` in `workvm/accounts.py` and `mac/cli.py`, `osascript`, `tmutil`, `sfltool`, `logger` and `pkgutil` in `install/root.py`.
- Where the less obvious ones start, second part: `nc` in `mac/screen.py`, `cfgutil` and `macvdmtool` in `mac/restore.py` (`mac/cli.py` names `cfgutil` only in a docstring), `stat` in `install/owner.py`, `true` in `selfcheck/check.py`, the metrics programs in `metrics/probes.py`.
- File tools by absolute path: `chown`, `chmod`, `mkdir`, `rm`, `rmdir`, `install` and `sh` in `install/admin.py`, `install/root.py`, `workvm/accounts.py`, `workvm/cli.py`, `workvm/unquota.py` and `workvm/volume.py`; `cp`, `mv` and `rm` in `install/update.py`.
- `env` in `lifecycle.py` (line 460), `install/runnerctl.py` and `login/profile.py`; `git` in `install/build.py`.
- The release step `scripts/release/runner_update.py` starts as root `git`, `launchctl`, `cp`, `mv`, `rm`, `mkdir`, `touch`, `sh`, `env` and `npm` (through `sudo -u`).
- `docker` starts only on the central executor's Linux host (`login/container.py`), never on a runner device.
- The watcher of the packet filter starts `pfctl`, `warp-cli`, `route` and `pkill` every 2 seconds as root, outside the runner.
- Target: the launcher starts only `limactl`, at most 4 at a time and 60 per minute (ADR-2020 L2); everything else is gone from macOS with its module.

## Outside this repository

Seen on the device of the stall, not installed by this repository; ADR-2020 O-2020-1 decides them.

- The operator's metrics exporter.
- The Cloudflare client of E-10 (13-work-vm.md section 6.3).
- Scripts of the operator.
- Remote login (SSH) and the operating system itself (A25 point 4).

Rule E-96, amendment of 2026-12-26, point 4 leaves none of these installed for good except the operating system; what each needs before it can go:

- The metrics exporter and the log and metrics agent: 31 alert rules of `deploy/monitoring/alerting/agent-platform.yaml` read the runner's textfile through them, so the hub serves those figures first, from what each device already reports to it.
- The Cloudflare client: the packet filter lets a work VM out through its tunnel alone (`workvm/firewall.py`), so it waits for O-2020-2.
- Remote login and its tunnel: the release command reaches a device over SSH (`scripts/release/runner_update.py`), and it also sets up the update service that installs later releases without it, so they wait for the launcher and its updates (ML-08, ML-12) and for O-2020-3.
- Screen sharing, printing, `cron`, a second PostgreSQL, a console session: nothing of this repository uses them.

## Placement of work on any device (E-78 point 6)

Rule [E-78](KONZEPT.md#e-78) point 6 (2026-12-11, „Keine Arbeit hängt an einem Gerät“) says that sessions, work VMs, tests, CI checks and image builds run on any device.
The built state contradicts it: "A work VM never runs on another device than its session" ([05-runner.md](spec/05-runner.md) section 3.7, [ADR-059](adr/059-work-vm-on-request.md) decision 11 and addendum 4 point 9: the workspace mirror is local).
[KONZEPT part D](KONZEPT.md#d-offen) lists it in the row of E-78, and [ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md) names it as its gaps V1 (work VM), V2 (test run), V3 (admission), V4 (browser VM) and V5 (child session); this section adds what it costs today and the packages that end it, and repeats neither.

What it cost on 2026-12-22, read with read-only queries of the production hub and the device logs (no device is named):

- From 13:00 to 14:00 UTC the hub opened 221 work start tickets (`hub.work_start`); 41 waited more than 60 seconds for their grant, and 58 never got one.
- In two hours 102 tickets got no grant, open for up to 53 minutes; at one moment 91 tickets waited across twelve devices.
- One device had 578 GiB free in its container against 558 GiB of promised growth, with 7 session VMs, 11 to 14 work VMs and 27 active sessions.
- A device with a container of 228 GiB was full with two session VMs (120 GiB free, 116 GiB promised) and started no work VM; 43 of its tickets got no grant in two hours.
- Every one of these tickets could be granted only on the device of its session.

How free the devices were at 13:44 UTC, read from the Agent API's device list (`load.cpu_pct`, `load.memory_pct`, `load.score_pct`, `capacity.disk_container_free_mib`, `capacity.disk_container_growth_mib`):

- On all twelve devices the disk bound: the share of the measured free disk not yet promised was 0.00 to 0.09 on nine devices and 0.19, 0.28 and 0.37 on three.
- These disk shares are `(free - growth) / free` of the container, shares of the measured free space, not of the device's disk; the share of the whole container that D-2020-15 defines needs the container's size, which only ML-21 reports, and is smaller still.
- CPU free was 0.78 to 0.96 and memory free 0.23 to 0.84 on the same devices.
- The load score of E-71 counts CPU and memory only, so it called the largest device 81 % free while only a share of 0.02 of its measured free disk was not yet promised, and new sessions kept going to devices where no work VM could start.
- E-71's yes-or-no question "room for the VM" asks only for the session's own VM, not for the work VMs the session will need.
- The owner decided on 2026-12-22 that the Agent API serves one figure of how free a device is, the disk included (E-71 as changed that day, ADR-2020 D-2020-15): ML-21 and ML-22.

Defects found with these figures, each with its package:

- (a) An unused work VM keeps its disk promise for its whole idle time (600 seconds, `WORKVM_IDLE_SECONDS`) while other tickets of the device wait for disk (`agent_hub/capacity/disk.py`): ML-15, closed by ADR-2928 (its package says how).
- (b) The hub grants one work start per device at a time, and each grant is held 10 to 15 seconds (`agent_hub/capacity/starts.py`, the `NOT EXISTS` of an open grant of the same device): ML-15.
- (c) The device logs `held_back=none` (`workvm/manager.py` `_measured`, from its own queue), and the session sees only "Waiting for central VM assignment", though the ticket waited with the reason `disk` (`hub.work_start.reason`): ML-16.
- (d) The job `capacity.rebalance` waits 150 ms to 2.1 s for its advisory lock (`agent_hub/capacity/rebalance.py` `_locked`, `pg_advisory_xact_lock` of the audit lock), at its longest above the default maximum of a statement, 500 ms ([E-87](KONZEPT.md#e-87), ADR-4525), a priority 1 defect: ML-14, a bug fix of its own and never behind a switch.

The owner sharpened E-78 point 6 on 2026-12-22, verbatim: „die anforderung ist klar! alle VM müssen austauschbar sein, es muss vollständig egal sein auf welchem gerät die vm läuft, sowas wie "ich starte nur auf meinem bestehenden gerät" darf es nicht geben“ (ADR-2020 D-2020-14).
So the deviation ends first: ML-19 (test run, #1776), ML-17 (child session, #2046 with its open points), ML-18 (work VM and browser VM) and ML-20 (CI check) come right after ML-01, together with ML-21 and ML-22 (the free figure and the placement by it), before every other package.
They take up the open pull requests of ADR-1774 instead of repeating them (Work in progress elsewhere).

Texts and code comments that still state the binding as a rule; each is corrected with the package named, or marked here as today's state:

- [05-runner.md](spec/05-runner.md) section 3.7, [13-work-vm.md](spec/13-work-vm.md) (note at its head, section 12.2a), [03-api.md](spec/03-api.md) (`test.run`) and [16-ci-runners.md](spec/16-ci-runners.md) (note at its head: sections 6.6, 17.3, 18.1 and 18.6, "no check is handed to another device"): marked in this pull request as today's state, an open deviation.
  ML-20 (#2098) corrected spec 16 into the new state (its section 18.1a).
- ADR-059, ADR-471 ("Work, browser and test VMs of a session run on the session's device"), ADR-631, ADR-819, ADR-910, ADR-953, ADR-1284, ADR-1452 and ADR-1882 (its amendment of 2026-12-21, "the reviewer never starts on its parent's device"): marked the same way by a line of their status.
- The docstring of `agent_hub.capacity.starts` and its comment of `pinned` in `_admit`: rewritten by #2097 (the first part of ML-18) as today's state, not a rule ("Room elsewhere").
- `agent_hub/capacity/stuck.py` (line 58, "a work VM stays on its session's device, so the session moves"): ML-18; #2142 names it as the state while the switch `work_vm_anywhere` is off or the device lacks `work.placed`, and places such a stuck start anew otherwise.
- `agent_runner/workvm/testrun.py` (line 65, "Without `placed` a run executes on the device of its session as before"): ML-19, whose #1776 rewrote the text and places a run where the runner takes part in placed runs, only while the hub's switch `placed_test_runs` is on (its environments in `src/agent_hub/features.json`; ML-19 stays open).
- The texts the revert #2036 restored, a subagent's preference for or fallback to its parent's device: [key-model.md](key-model.md) (subagent), [03-api.md](spec/03-api.md) (the closed parent device and the hub's terms of room), [05-runner.md](spec/05-runner.md) section 13 and [device-certification.md](runbooks/device-certification.md) ("What does not change").
  They are marked in this pull request as today's state, ended by ML-17 (and by ML-18 and ML-19 for the work VMs, test runs and browsers that stay).
- The comments of `agent_hub/operations/placement.py` (module docstring line 8, `_bound`, `device_for` lines 182 to 190, "the child stays with its parent"): ML-17.
- Code comments change in the pull request that changes their code; this pull request changes documents only.

Acceptance of every placement package:

- A test starts the VM on a device other than the session's and shows that the work goes on unchanged: the same workspace byte for byte with file modes and uncommitted changes, the same outputs, exit codes and files back, each command exactly once (ADR-1774 section 6, the same scenario once on one device and once on two).
- After its release the production figure falls to zero: the tickets of `hub.work_start` of its kind that waited more than 60 seconds or got no grant while another eligible device had room (`hub.work_start.room_elsewhere`, recorded by ML-18 at every judgement).
- No package introduces or keeps a start that is possible only on the caller's own device.

## Work packages

Each package is one pull request; production keeps working after each.
The order (the owner's decisions of 2026-12-22 on E-78 and E-71, D-2020-14 and D-2020-15): ML-01; then ML-21 (the free figure, #2059), ML-19 (#1776, built) and ML-17 (#2046); then ML-18 (work VM and browser VM), ML-22 (placement by the free figure) and ML-20 (CI check); then ML-14, ML-15, ML-16, ML-02, ML-03, ML-04, ML-05, ML-06, ML-07, ML-08, ML-09, ML-10, ML-11, ML-12 and ML-13.
ML-21, ML-19 and ML-17 need no other package and may go side by side; ML-18 is the first placement package of a VM with new code, and its brief follows the packages; ML-22 changes the order of every placement, those of ML-17, ML-18 and ML-19 included, so it follows them.
ML-14 is a priority 1 bug fix ([E-87](KONZEPT.md#e-87)) that changes no placement, and ML-02 (#2031) waited for no placement package; neither holds a placement package back.
No package introduces or keeps a start that is possible only on the caller's own device.
State on 2026-12-24 (`develop` 0081b9a; #1894, #2160 and #2167 at `develop` f75018a; ML-16 and #2234 at `develop` 1f1aa14; #2579 at `develop` 003f945), and on 2026-12-27 for ML-06, ML-15, ML-18, #2651, #2902 and the switches (`develop` 7d69364), the order unchanged:
- Merged: ML-01, ML-02, ML-03, ML-04, ML-14, ML-16, ML-17, ML-19, ML-20, ML-21, ML-22, the first part and step 1 of the second part of ML-05, the first and second parts of ML-06 with the follow-up #3176, defect b of ML-15 and the first five parts of ML-18 with #2806; ML-03, ML-05, ML-06, ML-17, ML-18, ML-19, ML-20 and ML-22 are behind switches, each named in its package.
  - Since 2026-12-24: the second part of ML-06 (#2885, `develop` 7d69364), the fourth and fifth parts of ML-18 (#2804, `develop` e5e2957; #2802, `develop` 1c0f509), #2806 (`develop` 5f8ed9c) and the follow-ups of ML-15 and ML-16 (#2651, `develop` 7a85da7).
  - On 2026-12-27: step 1 of the second part of ML-05 (#3200, `develop` 564d32f) and the follow-up of ML-06 (#3176, `develop` 84a4ebb).
  - Later on 2026-12-27 (read at `develop` 2ed0221, so the line "Merged" above is short of them): steps 2 and 3 of the second part of ML-05 with their follow-ups (#3292, `develop` 1cbbd9c, and #3342, `develop` 0ae6144; #3348, `develop` 17e2d3b, and #3376, `develop` 37cefb8) and point (a) of ML-17 (#2965, `develop` 457deb2); see their packages.
- Open in the placement step: the acceptance of ML-17, the rest of ML-18 (its package names it: its acceptance on `dev` with three devices, not evidenced and no condition of its switch since the owner's decision of 2026-12-29) and the rest of ML-19 (its acceptance and its switch; its violations over 100 ms are no condition any more, see its package).
- In work, an open draft of the task of ADR-2020: #3292, step 2 of the second part of ML-05 (the image executor on the archive channel); merged since (`develop` 1cbbd9c, see above).
- Closed without merge: #2902 (the session VM fetches a checkout itself), closed on 2026-12-27 as superseded by #3055 (`develop` 8699de4, the addendum of [ADR-370](adr/370-github-quota.md) "Git data travels over the Git protocol")
  - Its codeload link would add a counted GitHub request and a read of GitHub from inside the session VM ([E-93](KONZEPT.md#e-93)), and GitHub's archive is not the commit's tree.
- Switches, as `src/agent_hub/features.json` holds them at `develop` 7d69364: `vm_launcher`, `central_images`, `guest_hub_link`, `ci_check_anywhere` and `placement_free_figure` on in `dev`, `stg`, `prd` and `local`; `child_anywhere` on in `dev`, `stg` and `prd`, off in `local`; `placed_test_runs` on in `local` only; `work_vm_anywhere` off everywhere.
  - Since then the owner's order of 2026-12-26 and the owner's decision of 2026-12-29 with #4319 (`develop` fda60518) changed `work_vm_anywhere`; its current values are only in `src/agent_hub/features.json`, and the acceptance run is not evidenced (package ML-18).
  - Of the conditions #2588 (`develop` 80a273b) names as not met, those of `central_images` and `child_anywhere` are open points of ML-05 and ML-17.
- Not started, no pull request: steps 4 and 5 of the second part of ML-05 (step 3 merged since, see above) and ML-07 to ML-13.
  - The rest of ML-06 after its second part and #3176 has no merged code, and no open pull request builds it (the open pull requests read on 2026-12-27 at `develop` 90ac40e).
    - What touches it since #3176 is #3355 (`develop` 7aee267): its runner code releases the error of a failed VM start (`agent_runner/vm/lima.py`, HOT-63), and its tests expect both forms of a VM's ID in the guest link answers; it builds no part of ML-06.
- Closed without code of its own: defect a of ML-15, by ADR-2928 (#2928), read on 2026-12-27 at `develop` 17e2d3b (see its package).
  - Still open of ML-15: one to-do of the reviews of #2232 that #2651 named and left open, and the review to-dos of #2232 and #2651 not judged here (see its package).
- What runs on macOS is unchanged: the launcher is built and signed (ML-04) but installed on no device until ML-08, so every item of the tables above still runs there, the runner daemon included.
"Release first" says whether a release must bring the devices first (E-89, [platform-release.md §1.2](runbooks/platform-release.md#12-a-release-that-raises-the-runner-version)); "Owner" says whether the package waits for a decision of ADR-2020 section 9.

- Package: ML-01
  - Title: The first safeguard in today's runner: no directory lookup and bounded process creation per VM call
  - Covered by: pull request #2019 (merged, `develop` c693dfc)
  - Depends on: none
  - Release first: yes, a runner release; no raise of the minimum
  - Owner: no
- Package: ML-02
  - Title: Today's daemons on a runner device lower their own limits with `setrlimit` at start (processes of their account, open files, no core files), and no plist carries a launchd limit key, the HOT-61 key of the runner included
  - Covered by: pull request #2031 (merged, `develop` 3f911fe)
  - Depends on: none; its process limit counts the spawner bound of ML-01
  - Release first: yes, a runner release, `workvm install` on each device with work VMs, and `agent-runner service install` once per device to take the HOT-61 key out of its plist
  - Owner: no
- Package: ML-03
  - Title: The launcher's contract and the hub's side: order, result and report schemas, the device routes and the hub's order queue per device, behind a switch that is off
  - Covered by: pull request #2109 (merged, `develop` b228cab): `contracts/launcher/objects.json`, `agent_hub/launcher/`, hub migration `20261222201830_launcher_orders`, the switch `vm_launcher` ([contracts/changes/ML-03.md](../../contracts/changes/ML-03.md))
  - State: behind the switch `vm_launcher` (its environments in `src/agent_hub/features.json`); nothing of the package is left
  - The title's words "behind a switch that is off" no longer describe the switch `vm_launcher` (its environments in `src/agent_hub/features.json`, last changed by #2588, `develop` 80a273b); no producer queues a `start` or `stop` order yet, packages ML-09 and ML-10 follow ([contracts/changes/ML-03.md](../../contracts/changes/ML-03.md)).
  - The image loop of ML-05 (#2231) queues the `delete` of a retired image that a device's launcher still reports, while `vm_launcher` and `central_images` are on (`agent_hub.images.store`, [contracts/changes/ML-05.md](../../contracts/changes/ML-05.md)); no launcher reports yet, because none is installed until ML-08.
  - Depends on: none
  - Release first: no, the hub only
  - Owner: no
- Package: ML-04
  - Title: The launcher program with the limits L1 to L10 and their tests (ADR-2020 section 6), the watchdog's snapshot of a stall included (D-2020-17), built and signed by the release, installed nowhere
  - State: merged (#2230, `develop` 4f878b1), with the follow-ups of its stall rehearsal #2470 (`develop` 042a382) and #2564 (`develop` e131a36); installed on no device until ML-08
  - Depends on: ML-03
  - Release first: no
  - Owner: no; the language is D-2020-1
- Package: ML-05
  - Title: Images are built in a build VM the hub orders and fetched by their digest (`vm/golden.py`, `workvm/image.py` leave the device)
  - State: the first part, the hub's side, merged (#2231, `develop` 7e9a1ad), behind the switch `central_images` (its environments in `src/agent_hub/features.json`); #2579 (merged, `develop` f0ca32c) shortens the audit-lock span of its place pass (ADR-1191, [F-PR2579](hub-call-inventory/F-PR2579.md))
  - The second part is cut into five steps ([contracts/changes/ML-05.md](../../contracts/changes/ML-05.md), "Second part"); each step and what is open for it:
    - Step 1, the placed image builds in the device's desired state: merged (#3200, `develop` 564d32f); `GET /v1/device/state` carries `vm_images`, inert while no runner announces `vm.image_build` or `central.images` (`agent_runner/sync/ws.py`).
    - Step 2, the image executor on the archive channel: merged (#3292, `develop` 1cbbd9c), its review follow-up merged with #3342 (`develop` 0ae6144).
    - Step 2, what it does: the executor takes the kind `vm_image` for the entries of `vm_images.stores`, reports `stored` and `refused`, and serves `GET /archive/v1/images/<sha256>` to the launcher's signed fetch, dormant until an executor announces `central.images`, which comes with step 4.
    - Step 2, open: the bounds of an upload come from the hub's entry, which no root signs, so an executor stores at most 64 GiB per entry and checks every byte against the reported digest.
    - Step 3, the builder inside the build VM (the chroot mode of the provisioning, a compressed qcow2): merged (#3348, `develop` 17e2d3b) with its follow-up #3376 (`develop` 37cefb8), no switch ([contracts/changes/ML-05.md](../../contracts/changes/ML-05.md), "Step 3").
    - Step 3, what it does: `images/provision/chroot-build.sh` with `agent_runner.vm.golden_chroot` runs the golden's own steps in a chroot of a build VM without KVM and leaves a compressed qcow2 with its SHA-256 and size, called by nothing until step 4.
    - Step 3, the follow-up #3376: the result of `close` is read before the phase counts as done, and every failure of a phase (an exit code other than 0, a shell that times out or breaks, a result of `close` out of form or above the bound) announces `image.failed` with the phase and raises `golden_chroot_failed`.
    - Step 3, also of #3376: `discard` never raises an `Exception`, so the build's own error stays the one raised.
    - Step 3, since #3465: a `close` line nested too deep for the JSON decoder (`RecursionError`) counts as out of form and fails the same way.
    - Step 3, measured in a test VM without KVM (`tr-15e00faa5b92`, 4 cores): 145.4 s, a qcow2 of 1.49 GiB.
    - Step 3, open: `inspect`, the probes and `build.json` under the image's own kernel; the smoke that needs a booted guest (services, health, selftest, TUI, updates), so the parity with an image built the old way; the identity of the Lima default user in one image for every device; the build time in a build VM of a Mac.
    - Step 4, the device side in the loop of the central builds: not started; open are the root signature of an image order (unsigned today, `contracts/api/platform-image-builds.request.json`) and the delivery of the source commit into the build VM.
    - Step 5, today's runner consumes a published image: not started; open is the start time of a Lima VM from a local qcow2 on a Mac, not measured yet, and the release step.
  - Open: the timing scenes of the twelve request paths that count the occupancy run in the heavy test runs of their directories (`docs/platform/test-results.csv` holds the last result of each run)
  - Of these scenes, the hub call inventory names figures with `central_images` on only for `POST /v1/device/work-start` ([V23](hub-call-inventory/V23.md)); #2588, which changed the environments of the switch, named the scenes as not run
  - Depends on: ML-03; with ADR-538 section 4c and WP-02
  - Release first: yes
  - Owner: no
- Package: ML-06
  - Title: The guest speaks to the hub itself: control, jobs, outbox and results of a VM no longer pass the runner (`guestlink/client.py`, `workvm/shell.py` `VmShell`)
  - State: the first part (the work VM's guest links itself to the hub and reports its health) merged, behind the switch `guest_hub_link` (its environments in `src/agent_hub/features.json`): #2235 (`develop` 6a86e41) and its follow-up #2336 (`develop` 53e725a)
  - State, second part: merged (#2885, `develop` 7d69364), behind the same switch: the session VM's guest links itself to the hub and reports its health (`agent_guest/hublink.py`, `agent_runner/vm/guest_hub.py`), and the runner's health pass asks no session VM itself that the hub names `live` within its bound
  - Merged: #3176 (`develop` 84a4ebb) follows up its to-dos (a stopped VM's code dropped at once, a link the hub's own answer withdraws forgotten); a strict elapsed-time bound of a guest's call is not built
  - Not merged: #2902 (the session VM fetches a checkout itself), closed as superseded by #3055 (state above)
  - Not merged: #3179 (the session VM's guest sends its journal to the hub itself), closed without a change; the journal slice is split by record kind instead, a plan in the third part of [contracts/changes/ML-06.md](../../contracts/changes/ML-06.md), nothing built
    - Why: the runner handles every journal record in its own store (`sessions/consume.py` `VmJournal._handle_part`): it opens sealed records with a key derived from the task's key, advances `session.state`, seals content events with the workgroup's epoch key and the device key, and takes command records and answers them
    - `session.state` and the outbox audits go to the hub once the hub owns the session's state machine (a package of its own); the command kinds go with the slice "operations and results"
    - Open, a decision of the owner on a boundary of trust: a seal of the content events the guest can make without a workgroup key; until each kind has its slice, the runner keeps reading the journal
  - Left: the test-run and CI polls and the guests' control, jobs, outbox and results, and for the session VMs prompts, output, operations, control and files ([contracts/changes/ML-06.md](../../contracts/changes/ML-06.md)); no merged code
  - Depends on: ML-03; with ADR-538 section 4a, WP-10, WP-11 and the gaps of ADR-1774; may be split by VM kind
  - Release first: yes, golden, runner and hub
  - Owner: no
- Package: ML-07
  - Title: The network boundary of the VMs without slot accounts, rehearsed on a test device, loaded once at installation, no watcher process
  - State: not started, no pull request (as ML-08 to ML-13)
  - Depends on: ML-04
  - Release first: yes, the installation on each device; the minimum rises (kind `vm`, connecting a VM)
  - Owner: yes, O-2020-2 (and O-2020-1 for the egress client)
- Package: ML-08
  - Title: The launcher installed beside the runner on every device, reporting only; the hub compares its report with the runner's
  - Depends on: ML-04, ML-07
  - Release first: yes, the installation on each device
  - Owner: no
- Package: ML-09
  - Title: Work, test-run, CI and browser VMs are started, stopped and deleted by the launcher on the hub's order
  - Depends on: ML-05, ML-06, ML-08; WP-03, WP-04, P11b (WP-20)
  - Release first: yes; the minimum rises (kind `vm`)
  - Owner: no
- Package: ML-10
  - Title: Session VMs are started, stopped and deleted by the launcher on the hub's order
  - Depends on: ML-09; WP-01, WP-06, WP-07, WP-11, WP-13
  - Release first: yes; the minimum rises (kind `vm`)
  - Owner: no
- Package: ML-11
  - Title: Transition: what is left of the runner runs in one Lima VM of the device, not on macOS (D-2020-5)
  - Depends on: ML-10
  - Release first: yes
  - Owner: no; the device VM stays a gap until the packages of the two other inventories and ADR-538 P5 to P7 have emptied it
- Package: ML-12
  - Title: The strip of macOS: runner, maintenance and CI daemons, PostgreSQL, slot accounts and group, sudo rules, wrappers, host tools, profiler and release layout go; the runbooks install the launcher only
  - Depends on: ML-11; P11a and P11b for the CI controller
  - Release first: yes, the installation on each device; `SERVICES` of `tests/platform/test_runner_only_hosts_vms.py` shrinks to the launcher
  - Owner: O-2020-1 for what of the operator's base operation stays
- Package: ML-13
  - Title: Recovery of a device without a login
  - Depends on: none
  - Release first: no
  - Owner: yes, O-2020-3
- Package: ML-14
  - Title: Bug fix: the job `capacity.rebalance` waits for no lock; it takes its advisory lock without waiting and skips the round while another holder has it, with a timing test of ADR-1191 (defect d)
  - Covered by: pull request #2058 (merged, `develop` 27e23d7): every step of the job takes the audit lock only with `pg_try_advisory_xact_lock` (`audit.chain.try_audit_lock`, called by `rebalance._locked`, so `rebalance.py` names no advisory lock itself), retried by `agent_hub.capacity.steps`, the stale flag cleared with `SKIP LOCKED` (`stuck.clear_stale`)
  - Left: the finding [F3](hub-call-inventory/F3.md) stays open until a measuring run has run `tests/platform/hub/capacity/test_rebalance_lock_timing.py`; no code is left
  - Depends on: none
  - Release first: no, the hub only; never behind a switch
  - Owner: no
- Package: ML-15
  - Title: The hub's work start grants: an unused work VM gives its disk promise back to a waiting ticket instead of holding it for its idle time (defect a), and a device gets several grants at once within its free room (defect b)
  - State: defect b merged (#2232, `develop` 9292064), not behind a switch; the follow-ups of its reviews merged with #2651 (`develop` 7a85da7); defect a closed by ADR-2928 (below); open: the to-dos below
  - Open, read on 2026-12-27 at `develop` 1dcddca:
    - A timing scene of `room.pick` (`agent_hub/capacity/room.py:522`, its batch `booked_many` at line 543) with many moves booking its candidates: the text of #2651 names it as an open to-do of this task ("one needs a commit")
    - Built by #3518: `tests/platform/hub/capacity/test_pick_timing.py` picks over every device of the estate of `test_work_start_timing.py`, each booked full by five moves, and asserts every statement within 100 ms and as many statements per pick as for three candidates
    - The review texts of #2232 and #2651 are not readable to the session that wrote this: `github.list_reviews` (operations 01a2b877-9a9d-7a7e-b292-8d414077e732 and 01a2b877-a308-7c8e-b576-1445bc807038) shows only passed verdicts without text, and neither pull request has a comment; the review to-dos of #2232 and #2651 the task holds are open and not judged here
    - Not of ML-15: the placing admission of ML-18 above 100 ms that #2232 measured (2 of 40 calls), the open point of #2142 in [V23](hub-call-inventory/V23.md), belongs to ML-18
  - Defect a: closed on `develop` without a pull request of its own, read again on 2026-12-27 at `develop` 17e2d3b; no code is left, and ML-15 has no change document
    - The hub holds no promise of a work VM for its idle time: [ADR-2928](adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md) (#2928) judges a start by the measured free space less the reserve less what the hub granted since that measurement
    - Code of that judgement: `agent_hub/capacity/disk.py` `judge_measured` and `agent_hub/scheduler/diskroom.py` `volume_rooms`; what the disks could still grow to decides nothing
    - A grant counts while `hub.work_start.granted_at` is later than `_SINCE` and later than the floor `now - WINDOW` (`agent_hub/scheduler/diskroom.py:206-210`, `RESERVED_SQL` at line 241, the floor at line 361)
    - `_SINCE` is the earlier of the time the hub received the device's capacity (`hub.device.updated_at`) and the device's measurement time `disk_measured_s` less `SKEW` of 60 s (line 202); a device that names no measurement time has only `updated_at`
    - So the first measurement that ends a grant is one the device took at least 60 s after the grant and the hub received after it; a measurement taken within 60 s of the grant leaves it counted, so a grant can survive the device's next measurement (a device reports every 15 s)
    - `WINDOW` of 10 minutes (line 276) ends every grant at the latest 10 minutes after `granted_at`, whether such a measurement came or not
    - After that only the disk the VM really wrote counts, as the device measured it
    - The device's own reclamation is not the hub's refusal of a start: `WorkVms.space_pass` (`agent_runner/workvm/manager.py:3348`, ADR-2928 point 9) acts by the device's own figure alone, no ticket and no answer of the hub
    - Its threshold: the room it measures (`diskfit.Figures.room_mib`, `agent_runner/vm/diskfit.py:143`: of each volume the free space less its reserve less the VMs it is starting, the smallest) below `START_GIB` of 16 GiB (`manager.py:3359`)
    - The hub refuses a start instead by its own judgement: the measured free space less the reserve less what it granted since that measurement, against that start's charge (above); the two can differ, for a grant the device has not started yet or one the hub still counts after the device's VM exists
    - At most one eligible VM goes per pass, and none when the figures are not known or the volume of the slot homes is away (`manager.py:3355-3376`)
    - Its order: a ready pool entry, else a ready warm session VM (`claim_agent_pool`), else the oldest stopped work VM (`_drop_one_stopped`, one without unsaved work first)
    - A work VM nobody uses is stopped by `idle_pass`, which runs before `space_pass` in each round of the same loop (`agent_runner/workvm/tasks.py:96` and `:101`), so `space_pass` can delete it in the same round as well as in a later one
    - Who stops it: `idle_pass` after `decisions.idle.workvm_s` without use; `pause` at once for a suspended session without a running job (`workvm/session_state.py`)
    - A VM of an ended session is deleted at once (`WorkVms.session_ended`)
    - Verified in the code and by `tests/platform/runner/workvm/test_disk_figures.py` (`test_a_short_disk_gives_unused_vms_back_one_per_pass`): the three kinds go one per pass while the room is short, and a running work VM in use stays
    - What keeps its disk, by design and not defect a: the running work VM of a working session within `decisions.idle.workvm_s` (600 s as hub migration `20261221211500_device_decision` seeds it), and one with a running job
    - Why: a session between two tool calls keeps its services, containers and background processes (HOT-32, `WorkVms.give_way`), and running work is never ended (ADR-2928 point 9); ending such a VM earlier would need a decision of the owner against both
    - Not verified: any effect in production
    - A runner from before DISK-MEASURED.md (#1855) is still judged by its own figure `workvm_disk_room_mib` (`disk.judge`), which no runner of this repository reports any more
  - Depends on: none
  - Release first: no, the hub only; a fix of the admission, not behind a switch
  - Owner: no
- Package: ML-16
  - Title: The reason of a waiting ticket reaches the device's log and the session: the hub names it (`disk`, `memory`, `cores`, with the figures), the device writes it as `held_back`, the session sees it instead of "Waiting for central VM assignment" (defect c)
  - State: merged (#2233, `develop` 7584d65), not behind a switch; the follow-ups of its reviews merged with #2651 (`develop` 7a85da7)
  - Depends on: none
  - Release first: yes, a runner release for the log line and the session's message; the hub sends the reason first as an added field
  - Owner: no
- Package: ML-17
  - Title: A child session is placed by the hub's order alone on any eligible device with room, never preferred on or bound to its parent's device or its parent's shared VM (ADR-1774 V5)
  - Covered by: #2046 (merged, `develop` 5271206), which brings back #1845 after its revert on develop by #2036 (d5d3322): `agent_hub/operations/placement.py` with a new `order` beside `device_for`, both without the parent, and `other_mover`, the waiting child of `agent_hub/sessions/child_retry.py` and the sweep of `agent_hub/scheduler/reschedule.py`
  - Follow-up: #2466 (merged, `develop` f73f4c8)
  - Switch: `child_anywhere` (its environments in `src/agent_hub/features.json`)
  - On develop 0081b9a `placement.py` has `order`, `device_for` and `other_mover`
  - State on 2026-12-24: the text of #2046 makes switching `child_anywhere` on wait for the acceptance of ADR-1774 section 6 on two devices
  - Open: #2588 (merged, `develop` 80a273b) changed the environments of `child_anywhere` and names that acceptance as not run
  - Left, first part: the acceptance of ADR-1774 section 6 on two devices; (b) the child of a test workgroup's shared task VM (ADR-112)
  - Point (a), a runner feature that starts a hub-placed child from the request its device holds: closed by #2965 (merged, `develop` 457deb2) with the feature `subagent.beside` (ADR-2928, [contracts/changes/START-CONFIRMED.md](../../contracts/changes/START-CONFIRMED.md), ADR-1774 gap V5 (a))
    - The device feature `subagent.beside` has no switch of its own: the runner announces it (`agent_runner/sync/ws.py`, `FEATURES`; `agent_hub/device/features.py` `SUBAGENT_BESIDE`)
    - The hub's filter of a child placed later takes the parent's device like every other one once that runner announced it (`agent_hub/sessions/child_retry.py` `taking`, under `fitting`)
    - For the next attempt of a refused or withdrawn child this works whatever the hub switch `child_anywhere` says: the sweep reads its candidates through `waiting_candidates` while the switch is on and through `candidates` while it is off, both with `fitting`
    - A first child that waits since its registration exists only while `child_anywhere` is on: only `placement._by_order`, which `device_for` takes while the switch is on (`_beside_parent` while it is off, never `Waits`), makes one (`agent_hub/sessions/child_retry.py` module docstring, "Such a child is created only while the hub switch `child_anywhere` is on")
    - While the switch is on, such a first child, since #4288 also one of its own program, waits too, instead of being denied, where only the parent's device of such a runner could ever take it (`_by_order`, beside `other_mover`), and the sweep places it there by the same `taking`
    - The hub lists such a child in the parent's device's own `sessions` with `child_prompts` and without `parent_elsewhere`; that runner starts it like a child of a parent elsewhere, from its own request, and follows it as a local child from its session row on (`agent_runner/subagents/remote.py`, "Beside its parent")
    - Not run: the acceptance on two devices; the hub places no child on its parent's device until that device's runner release announces the feature
    - #3402 built the same point with a feature of its own and, after #2965 merged, keeps none of that code
  - Left, second part: (c) a parent whose runner lacks `capacity.move`
  - Point (d), a review subagent of its own program never started on its parent's device at its registration (#1988): closed by #4288 for either program where the parent's runner announced `child.program` (ADR-1774 gap V5 (d), ADR-1882, second amendment of 2026-12-29)
  - Depends on: none; a child needs no workspace of its parent
  - Release first: no for the hub part; yes for point (a), a runner release; until it, no device announces `subagent.beside` and the hub places as before
  - Owner: no
- Package: ML-18
  - Title: A work VM and a browser VM start on any eligible device with room: the hub grants the start on the best device by the occupancy order, the caller's own device only as one candidate among the others, and the session's calls and changed files reach the VM through the stream of ML-19 (ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13)
  - Code, hub: `agent_hub/capacity/starts.py` (`_admit`, `pinned`, `_move`, `dispatch`, the answer with the placement), `agent_hub/runplace/` of #1776 (a placement of kind `work`), `agent_hub/scheduler/load.py`, the desired state of the target
  - Code, runner: `agent_runner/workvm/service.py` (`HubLink.start_request`), `agent_runner/workvm/manager.py` (`_central_start`, `Deps.shell_for`), `agent_runner/runplace/` of #1776, a new `agent_runner/workvm/remote.py`; the brief follows the packages
  - Covered by, first part: pull request #2097 (merged, `develop` 6afe3be): the record `hub.work_start.room_elsewhere` at every judgement without a grant (migration `20261222190010_work_start_room_elsewhere`, `agent_hub/capacity/starts.py` `_room_elsewhere`), so the figure of the acceptance has its value before the placement; the bookings it reads share the bound `WEIGHED` with the move
  - Covered by, second part: pull request #2142 (merged, `develop` 58def9c), behind the switch `work_vm_anywhere` (its environments in `src/agent_hub/features.json`); #2172 (merged, `develop` 7fdb238) reads the disk reservations once per work start
    - a start of the kind `work` of a caller that announced `work.placed` is placed on the first eligible device with room, without `stay()`, `stays`, `pinned` by `depth` or `rebalance.consider`
    - `agent_hub/workplace/`: the placements in their own table `hub.work_placement`, the answer `placed`, the routes `POST /v1/device/work-placements/report` and `cancel`, the section `work_placements` of the desired state
    - `agent_hub/capacity/stuck.py` places such a stuck start anew instead of moving the session
    - `agent_runner/workvm/remote.py` (`RemoteShell`, `RemoteServer`, the sealed and numbered call records over an abstract `Link`) with the acceptance test on one device and two (`tests/platform/runner/workvm/test_remote_shell.py`)
  - Covered by, third part: pull request #2236 (merged, `develop` 1afbc07), behind the same switch ([contracts/changes/ML-18-CALLS-STREAM.md](../../contracts/changes/ML-18-CALLS-STREAM.md))
    - the phase `calls` of `agent_hub.runplace.stream`, an end admitted against `hub.work_placement` (`agent_hub/workplace/stream.py`) and the hint `work.call`
    - `agent_runner/workvm/calls.py`, the `Link` of `agent_runner.workvm.remote`
  - Covered by, fourth part: pull request #2804 (merged, `develop` e5e2957), the session's device (the source), without effect while `work_vm_anywhere` is off
    - `agent_runner/workvm/placed_source.py`: the start, the calls, the end and the daemon pass `workvm_placed` of a placed VM
    - `HubLink.start_request` takes `placed`, `_central_start` makes no local `attempt()` for it, `Deps.shell_for` returns its `PlacedShell` over `RemoteShell`
    - the record of the VM names its placement, target and sealed call key (runner migration `20261226224858_workvm_placed`)
  - Covered by, the source's own conditions: pull request #3328, places nothing while `work_vm_anywhere` is off ([contracts/changes/ML-18-UNREADY-DEVICE.md](../../contracts/changes/ML-18-UNREADY-DEVICE.md))
    - a session's device without a work image, without the volume of its slot homes or without its boundary asks the hub before it refuses (`WorkVms._elsewhere`), and its polls name the reason as `unready`
    - the hub leaves that device out while the polls name it (`agent_hub.workplace.store.admit`)
  - Covered by, fifth part, the target: pull request #2802 (merged, `develop` 1c0f509), inert while `work_vm_anywhere` is off
    - `agent_runner/workvm/placed_target.py` carries out `work_placements` (the reconcile step of that name) and joins the calls at the hint `work.call`
    - the scratch files of a placement's calls are sealed with its task's key, and none is written without it (#3335, ADR-776 section 2b)
    - its bounds: #3466 - 1 GiB of kept answers per placement besides the newest and those being sent, no file of a call cancelled with its placement, volume opened with the target's key, a stopped VM no job list starts, a browser only its source ends
    - a running placement is not taken up again after a restart of the daemon: what makes a repeated call safe lives in memory only (`remote.RemoteServer`), so it ends with the reason `restart`, once the hub decided that it ends (#3644)
    - the hub takes the samples of a placed work VM from its target (`agent_hub/outbox/handlers_metrics.py`)
  - Covered by, sixth part, no VM outlives its source: pull request #3319, reports an empty list while `work_vm_anywhere` is off ([contracts/changes/ML-18-ORPHANED-PLACEMENTS.md](../../contracts/changes/ML-18-ORPHANED-PLACEMENTS.md))
    - `placed_source.py` keeps an end without a VM row until the hub took it (runner migration `20261227132219_workvm_placement_end`) and reports every minute the placements it holds
    - the hub ends a running placement two reports in a row do not name (`agent_hub/workplace/store.py` `held`, hub migration `20261227132217_work_placement_missing`)
  - Covered by, a call without an answer: pull request #3460, without effect while the switch `work_vm_anywhere` is off
    - after a restart of the target's runner no call runs twice, and the source ends an open one with the hub's word on the placement (`PlacedShell`, `remote.Sent`)
    - the tool error says once whether the command ran, did not run or may have run (`manager.CommandLost`), and the VM ends at once
    - a device that becomes unready between its two looks asks the hub before it refuses (`WorkVms.obtain`)
  - Covered by, seventh part, a stopped VM keeps its disk: pull request #3455, the hub ([contracts/changes/ML-18-STOPPED-PLACEMENTS.md](../../contracts/changes/ML-18-STOPPED-PLACEMENTS.md))
    - the state `stopped` with `kept_until` (hub migration `20261227192456_work_placement_stopped`), `stop` and `resume` of `agent_hub/workplace/store.py` and the job `workplace.kept`
    - the runner's part is released only after every hub runs this one: an older hub leaves a stopped placement out of the target's orders, so its disk would be deleted
  - Covered by, seventh part, the runner: pull request #3469, inert while `work_vm_anywhere` is off ([contracts/changes/ML-18-STOPPED-PLACEMENTS-RUNNER.md](../../contracts/changes/ML-18-STOPPED-PLACEMENTS-RUNNER.md))
    - `placed_source.py` has the hub stop a session's or task's VM and starts it again from its disk on the same target, or says why not
    - `placed_target.py` keeps the disk of a stopped placement, also over a restart of the daemon (runner migration `20261227194730_workvm_kept_placement`)
    - both name the attempt (`resumed_at`) in their requests and reports, so a late one of an older attempt changes nothing
  - Covered by, the announcement of `work.placed`: pull request #3488, without effect while the switch `work_vm_anywhere` is off ([contracts/changes/ML-18-ANNOUNCED.md](../../contracts/changes/ML-18-ANNOUNCED.md))
    - `agent_runner/sync/ws.py` names the feature, with the raise files `runner_raises/PR-3488.json` of the kind `rule` (E-89)
    - a target whose join the hub refuses `busy` opens its end again while the source's end waits (`calls.JOIN_TRIES`)
    - a stopped VM goes on starting when its session gives up the process it starts for after 30 s, so a VM that takes longer still comes up (`PlacedTarget._running`)
    - no idle stop takes a VM in which a long-lived process of its session lives, and its idle time counts from the end of that process (`WorkVms.placed_processes`)
    - no idle stop takes a VM while the input or output of a call moves on, because every piece counts as a use (`PlacedTarget._moved`)
    - the end-to-end test of the production runners on the hub over the device sockets: `tests/platform/hub/stream/test_work_call_stream.py`
  - Covered by, no kept disk is lost by a restart or a refused report: pull request #3629, without effect while the switch `work_vm_anywhere` is off ([contracts/changes/ML-18-KEPT-OVER-RESTART.md](../../contracts/changes/ML-18-KEPT-OVER-RESTART.md))
    - after a restart the target stops a placed VM with its disk and lets the hub decide (`WorkVms._adopt`, `PlacedTarget._left`); one it had stopped itself it reports `stopped`
    - a refused report ends a resume or a running placement only as `not_found` (`PlacedTarget._report`)
    - the source stops a VM on its side whose placement the hub names `stopped` (`PlacedSource._follow_stop`), with the raise files `runner_raises/PR-3629.json` of the kind `rule` (E-89)
    - of a job a placed VM's device gave no word on, the session hears that it is not known whether it finished (`WorkVms._settle_runs`)
  - Covered by, the hub decides the end of a kept disk: pull request #3644, without effect while the switch `work_vm_anywhere` is off ([contracts/changes/ML-18-END-DECIDED-AT-HUB.md](../../contracts/changes/ML-18-END-DECIDED-AT-HUB.md))
    - the target asks for the end (`ending`) before it deletes the disk of a VM the hub may count as running, and the hub decides it under the lock of a stop and a resume (`agent_hub/workplace/store.py` `report`)
    - the target keeps the disk until the hub's `kept_until`, never by a time of its own (`WorkVms._disk_goes`, runner migration `20261228081500_workvm_kept_until`), with the raise files `runner_raises/PR-3644.json` of the kind `rule` (E-89)
    - one guard asks for a stored proof before every deletion of such a disk (`WorkVms._disk_goes`, runner migration `20261228101500_workvm_disk_proof`), pull request #3683
    - the hub gives a runner below version 141 or unknown no placed work VM, new or resumed (`agent_hub/device/runner_version.py` `KEPT_DISK_VERSION`), pull request #3814
      - one that falls below it starts nothing it has not started yet, delivered or not: a first start is judged anew, a resume is stopped again (`agent_hub/workplace/store.py` `Placement.withheld`), pull request #3828
    - the device's disk figures leave such a disk out of the room a start takes back (`WorkVms._reclaimable`), with the raise files `runner_raises/PR-3683.json` of the kind `rule` (pull request #3683)
  - Covered by, a placed test VM keeps its cores: pull request #4329 ([contracts/changes/ML-18-PLACED-TEST-VM-CORES.md](../../contracts/changes/ML-18-PLACED-TEST-VM-CORES.md)), found by Review 2 of #4319
    - the target judges no one-core rule of its own: the session's device and the hub's admission cap an ordinary work VM, and the test VM of a `test.run` the hub places with its cores starts there (`agent_runner/workvm/placed_target.py`)
    - the target holds a placed VM to the bound it gives a test VM, not to the default limit of work VMs (`Settings.largest`, `HUB_SIZED_SCOPES`)
    - the hub gives a runner below version 179 or unknown no placed work VM, new or resumed, and places nothing for its sessions (`KEPT_DISK_VERSION` until #4367 raised it, the raise files `runner_raises/PR-4329.json` of the kind `rule`)
  - Covered by, a placed start keeps whether it is a test VM or an ordinary work VM: pull request #4367 ([contracts/changes/ML-18-PLACED-VM-SCOPE.md](../../contracts/changes/ML-18-PLACED-VM-SCOPE.md)), found by Review 2 of #4329
    - the source names the scope of its work start, and the hub lifts the one-core rule only for a start named the test VM while its `test.run` runs (`agent_hub/capacity/starts.py` `_exempt`)
    - the source holds a waiting start to the cap again before each poll and before it takes a placement (`WorkVms._central_start`)
    - the placement keeps the scope (hub migration `20261229121500_work_placement_scope`), and the target holds an ordinary placed VM to the cap and the bound of its work VMs again and samples a placed test VM as `test_run` (`WorkVms.placed_within`, `placed_scopes`)
    - the hub gives a runner below `KEPT_DISK_VERSION` or unknown no placed work VM, new or resumed (the raise files `runner_raises/PR-4367.json` of the kind `rule`)
  - Covered by, vault items and SSH keys stay with the organization's own devices: pull request #3778 (rule E-62, ADR-101 section S1c)
    - the hub places a work VM of a session on an own device only on own devices of that organization (`agent_hub/workplace/store.py` `eligible`)
    - the runner opens no item and forwards no key for a VM on a device its verified membership log does not prove an own one (`WorkVms.credentials_allowed`), with the raise files `runner_raises/PR-3778.json` of the kind `rule` (E-89)
    - the runner asks that before it opens the VM's volume and sends the workspace, right before the use, and while an SSH agent connection is open (`sshagent.Link.may_use`), with the raise files `runner_raises/PR-3828.json` of the kind `rule` (pull request #3828)
  - Left (each read again with #3488):
    - the screencast and the SSH agent relay of a placed VM: carried by `RemoteShell.spawn` and `RemoteServer` of `agent_runner/workvm/remote.py` with #2806 (merged, `develop` 5f8ed9c, [contracts/changes/ML-18-DUPLEX-PROCESSES.md](../../contracts/changes/ML-18-DUPLEX-PROCESSES.md))
      - both ends are wired with #3456 (`PlacedShell.spawn`, and `placed_target` gives `Calls.add` its `spawn`), which also adds the browser's screen and the files of `browser_upload` ([contracts/changes/ML-18-CONNECTED-PROCESSES.md](../../contracts/changes/ML-18-CONNECTED-PROCESSES.md))
    - the places of a device socket for placed VMs: done with #3341, since #4569 64 ends of the phase `calls` (16 before) beside the 4 of placed runs, each with its own lane (`agent_hub.runplace.stream`, "Lanes" and "Places")
      - all calls and long-lived processes of one placement share one stream, which holds one place at the source and one at the target, both on the same socket when one device is both
      - it is open while a call or a process runs and `IDLE_SECONDS` longer, so a screencast or relay holds it for its whole duration
      - 48 placed VMs in use at a device in one role (twelve before #4569) leave its further calls in that role `busy`, and 32 whose source and target it is all its further calls, never a placed test run
    - the test VMs of a workgroup's `test.run` over that stream: repaired with #4569
      - measured in production on 2026-12-30 (UTC), one workgroup: until 15:00 2 of about 960 `test.run` failed `workvm_unavailable`; the first ones after that failed at 15:02, and from 16:00 to 18:52 495 failed and 446 succeeded
      - the runner that takes part in placements came with the release after 14:22, which is inferred from the times: neither the runner version of each device nor the number of streams open at once was read
      - a run holds its place for its whole duration, and the call that found none of the twelve gave up after 10 s per attempt, reported as an encrypted volume that could not be opened: a role has 48 places, a call tries for a minute per attempt, and the message tells the two apart
      - a workspace of 320 to 450 MB did not arrive within the 600 s of a mirror, which counted its way through the hub: that way counts no more while it moves on (`placed_source.PlacedShell`)
      - left: the rate itself; what limits it (the line of a device or the hub) was not measured, and a workspace travels uncompressed, so the acceptance run of ML-19 has to measure it with as many runs at once as a workgroup has
    - the acceptance run on `dev` with three devices (#2236 names it): no record of it is found, so it is not evidenced and stays left
      - in `dev` the switch went on first, as the means of that run, by the owner's order of 2026-12-26
      - the run was named as the condition for `stg` and `prd`; by the owner's decision of 2026-12-29 the switch went on there without it, with #4319 (`develop` fda60518, after its repair #4329, `develop` b5c565ce), so it is no condition of the switch any more
      - merged into `develop` or `staging` is not live in production: that takes the release into `main`, its rollout and runners of `KEPT_DISK_VERSION` or newer (since #4367 its raise file `runner_raises/PR-4367.json`)
  - The docstring of `agent_hub.capacity.starts`, the comment of `pinned` in `_admit` and `agent_hub/capacity/stuck.py` name the binding as the state while the switch is off or the feature missing
  - Depends on: ML-01 and ML-19 (its stream, for what is left after the second part); takes up #1894 (the device state's children)
  - Release first: yes, the hub, then the runner; the minimum does not rise (ADR-1932), because the hub places a start elsewhere only between devices that announce the feature, so no older runner gets an order it carries out wrongly
  - Owner: no; the design keeps E-67, E-87, E-92 and E-96 (D-2020-13, D-2020-14)
- Package: ML-19
  - Title: Every test run starts on the least loaded eligible device, and its sealed workspace and result pass between the devices as frames on their device sockets with credit flow control, nothing kept at the hub (ADR-1774 V2, V3 for runs, V9)
  - Covered by: #1776 (merged, `develop` d9e9546, 2026-12-23; its follow-up #2165): `_dispatch_run` and `_admit_run` of `agent_hub/capacity/starts.py`, `agent_hub/runplace/` (store, routes, stream), `hub.run_placement`, `agent_runner/runplace/source.py` and `target.py`
  - State: behind the switch `placed_test_runs` (its environments in `src/agent_hub/features.json`); ADR-1776 section 8 names the violations V1, V7, V23 and V66 of the hub call inventory; since its amendment of 2026-12-27 their repair is no condition for widening the switch
  - Left: the physical acceptance of ADR-1774 section 6 on two devices (a person's decision is requested in #1776), the condition of ADR-1776 for switching it on
    - in `dev` the switch goes on first, as the means of that run, by the owner's order of 2026-12-26; `stg` and `prd` need the passed run
  - Not repaired, V66: one `POST /v1/device/run-placements/cancel` of 111.2 ms; #2167 was closed unmerged on 2026-12-24 by the owner's decision that every commit stays durable; the entry stays open and is no condition of the switch
  - Not repaired, V23: a `COMMIT` of `POST /v1/device/work-start` over 100 ms; #2160 was closed unmerged on 2026-12-24 by the same decision, and by the owner's instruction of 2026-12-27 such an overrun is entered with its real value and not repaired, so V23 is no condition of the switch ([V23](hub-call-inventory/V23.md) keeps the figures)
  - Not repaired further, V1: #1894 is merged (`develop` 0a5f080); V1 stays a violation of the hub call inventory until a run of CI measures it within the bound, and is no condition of the switch
  - Not repaired further, V7: the first `POST /v1/tasks` after a restart that #1776 found was worked on by #2161 (merged, `develop` 88075dd)
  - [V7](hub-call-inventory/V7.md) keeps that call open at priority 1 until a run on the release runners shows otherwise; it is no condition of the switch
  - Depends on: ML-01
  - Release first: yes, the hub first, then the runners
  - Owner: no; the physical acceptance needs a person's decision of an environment
- Package: ML-20
  - Title: A CI check starts on any eligible device with room, never only on its controller's device (ADR-1774 V6)
  - State: merged (#2098, `develop` 7a42103), behind the switch `ci_check_anywhere` (its environments in `src/agent_hub/features.json`); #2171 (merged, `develop` a13b96a) keeps the history of `hub.ci_placement.started_at`
  - Covered by: pull request #2098, spec 16 §18.1a: the hub places a check its controller's device has no room for on an eligible device of the workgroup with room (`agent_hub.ciplace`, `hub.ci_placement`, behind the switch `ci_check_anywhere`).
    That device's CI VM fetches the head from GitHub itself, from inside the VM, through the short-lived codeload link the controller names (sealed under the workgroup key, no code at the hub), and runs the whole check, so neither the stream of ML-19 nor the remote shell of ML-18 is needed; the result comes back sealed through the hub
  - Decision D-2020-14 of the task (2026-12-22): macOS gets nothing new; the runner on macOS neither downloads the archive nor creates a spool directory for it; it passes the sealed order's link into the CI VM's start, the VM (inside Lima) downloads it with the network it has for everything else, and the runner relays the reports over its existing connection
  - Note of 2026-12-22: the package's text above named the stream of ML-19 for the head archive; ML-20 no longer needs it, because the target's CI VM downloads the archive itself (the package itself is unchanged)
  - Left: the room is judged by the room rules of the central builds (the free CPU, RAM and disk hold the check's own VM, ADR-2928; a claimed check counted until the device's capacity sample shows its VM).
    Among devices of equal occupancy the placement orders like every other since ML-22 (#2139): by the stored free figure while the switch `placement_free_figure` is on and every device with room has one, else by the load score.
    Every runner device announces `ci.placed_check` (since 2026-12-30, ADR-1316 P11b; before, only one with a CI area); the kind `ci` of `agent_hub/capacity/starts.py` stays pinned, now to the device the hub placed the check on
  - Depends on: none on the base branch; with P11a and P11b, which take the controller off the devices
  - Release first: yes, the hub first (the routes behind the switch), then the runners (one raise file of the runner version, `PR-2098.json`); the switch is switched on after both
  - Owner: no

- Package: ML-21
  - Title: The hub computes, stores and serves every device's free capacity, the smallest free share of CPU, memory and disk (ADR-2020 D-2020-15, E-71 as changed on 2026-12-22)
  - Covered by: pull request #2059 (merged, `develop` 0cbb1aa)
  - Code, runner: `agent_runner/workvm/service.py` `disk_measured_of` passes the container's total, which `volume_bytes` reads already, to `agent_runner/vm/diskfit.py` `figures`, and `Figures` reports `disk_container_size_mib`; measured only (E-76)
  - Code, hub, report: `agent_hub/stream/ws.py` accepts `disk_container_size_mib` in a heartbeat beside the other disk figures, `agent_hub/scheduler/core.py` reads it among the optional counters, and a new `core.free_share` computes the figure
  - Code, hub, store: `agent_hub/stream/presence.py` `record_load` computes it with the reservations of that device (`diskroom.reservations`, `diskroom.session_room_mib`) in the transaction of the score and writes `hub.device_load` and `hub.device`; the migration is made with `scripts/new_migration.py`
  - Code, hub, serve: `agent_hub/scheduler/load.py` `LOAD_COLUMNS`, `stored_load` and `load_json`, and `agent_hub/scheduler/core.py` `core.Load` (`free`, `free_binding`, `free_shares`), served by `agent_hub/platform/fleet.py` and `agent_hub/workgroups/read.py`; the device row contract and 03-api.md section 4.5 name the fields
  - Acceptance: `tests/platform/hub/scheduler/test_free_share.py` (the minimum, the binding resource, the clamp to 0..1, null without the size or the disk figures, the hub's reservations counted); `tests/platform/hub/stream/test_presence_free.py` (stored with every measured heartbeat, in the history and on the device, never moved back)
  - Acceptance, API and time: the device lists give `free`, `free_binding` and `free_shares` from stored columns; the heartbeat's handling and both device lists stay within their maximum at production volume, before and after (ADR-1191 section 6); a runner test that `disk_container_size_mib` is the container's size
  - Depends on: none
  - Release first: yes, a runner release for the size figure; the hub serves null for a device that does not report it yet, and no minimum rises
  - Owner: no
- Package: ML-22
  - Covered by: pull request #2139 (merged, `develop` f845d0b), behind the switch `placement_free_figure` (its environments in `src/agent_hub/features.json`)
  - State: #1776 merged after it; on develop 614fd22 `load.candidates` takes `run` and computes `by_free = free and not run`, so a run target is read without the free figure
  - Its comment says why: a placed test run's targets are judged on the test VM's needs (`starts._run_ranked`, ADR-1776), not on the work VM a new session lets expect (`_with_free`)
  - Paths of #2139: the session placement, a child's device (`operations/placement.py`), a work start (`capacity/starts.py`) and the central builds (`centralbuilds/store.py`, `core.free_key`) take the figure from `load.candidates`; while the switch is off the candidates' statement and every order are those of before
  - Conflicted with: pull request #1776 (another task, merged after #2139) changes the same `scheduler/load.py`, `scheduler/diskroom.py`, `operations/placement.py`, `spec/03-api.md`, `hub-call-inventory.md`, this file, `shard_seconds.json` and `timing_seconds.json`
  - The conflict: a trial merge conflicts in `load.candidates` and `load._rows` (#1776's `run` against #2139's `by_free`, `_reserved(..., run=run)` against `_with_free`)
  - Its resolution as planned: whichever merges second keeps both; `_rows` and the statement take `run` and `by_free`, and a run target keeps its whole reservations (`_reserved`) and takes the figure (`_with_free`), so its run placement (`_run_ranked` over `core.order`) is ordered by the figure too
  - As built on develop 614fd22: a run target keeps its whole reservations (`_reserved(..., run=run)`) but does not take the figure; `candidates` returns the run targets before `_with_free`
  - Left against the acceptance below (a test run placed by the same order as a child session and a work VM): the run placement ordered by the free figure, or a decision that a test run keeps its own order
  - Left in #2139: the expected work VM is counted for the sessions placed without their session VM (`Reserved.sessions`); a session that has its VM but no work VM yet is not counted, and a move or a child keeps its own room test
  - Title: The placement of sessions, work VMs, test runs and child sessions goes by the free figure: the yes-or-no question "room for the VM" also counts the work VM a new session lets expect, and among devices of equal occupancy the freest comes first (D-2020-15)
  - Code, hub: `agent_hub/scheduler/core.py` (`Candidate.fit` with the expected work VM, `choose` and `room_key` with the free figure in the place of the score, `STRAIN_DISK` on the same room), `agent_hub/scheduler/diskroom.py` (`Reserved` with the expected work VMs of placed sessions without a work VM, inside `RESERVED_SQL`'s bound)
  - Code, hub, the other placements: `agent_hub/operations/placement.py` (`device_for` on develop; `order`, which #2046 adds), the run placement of #1776 (`_admit_run`), `agent_hub/capacity/starts.py` (the order of ML-18) and `agent_hub/scheduler/reschedule.py`, all through the same order
  - Expected work VM: one of 1 core per new session, the size of a start that names none (E-84 point 2), its disk and memory by the device's class (`vm_size.disk_gib`, `vm_size.memory_mib`); it stops counting with the session's first work start or its end; once ML-18 places work VMs anywhere it counts against the room of the workgroup's devices together, not against the session's device alone
  - Acceptance: a device with CPU and memory 81 % free whose disk room cannot hold the session VM and the expected work VM gets no new session while another has room for the session VM and the expected work VM; among devices of equal occupancy the freer one comes first; a child session, a test run and a work VM are placed by the same order
  - Acceptance, time and production: `POST /v1/device/work-start`, the session placement and `GET /v1/device/state` within their maximum at production volume, before and after; after the release no new session goes to a device whose disk cannot hold its session VM and the expected work VM, and the figure of ML-18 (tickets that waited over 60 s or got no grant while another device had room) falls
  - Depends on: ML-21, and ML-17, ML-18 and ML-19, whose placements it orders; the `room_elsewhere` figure and its acceptance stay with ML-18
  - Release first: no, the hub only
  - Owner: no

Devices of an organization and the controller of dedicated Macs get no package until O-2020-4 is decided.

## Brief of ML-18: a work VM on any device

The first placement package with new code; it builds on the placement store and the stream of #1776 (ML-19) and changes nothing of how a session works with its VM.

Hub:

- `agent_hub/capacity/starts.py` `_admit`, kind `work`: the caller's device is one candidate of `judge(load.refreshed(...))` like every other, without the preference of `stay()` and of `stays` in `_move`.
- The first candidate by that order that offers the size and holds no open grant (`_offering`), has room by `room.has_room` with `room.booked_mib` and whose disk fits by `disk.judge` with `disk.reservations` of that device gets the grant; at most `WEIGHED` devices are weighed, as today.
- No work start calls `rebalance.consider` any more: no session or task moves to place one of its VMs (ADR-1774 section 3); `agent_hub/capacity/stuck.py` places a stuck start anew instead of moving the session.
- `pinned` keeps only the kind `ci`, which since ML-20 is the device the hub placed the check on (`agent_hub.ciplace`); `depth != 0` goes, so a subagent's work VM is placed like any other.
- A grant on another device than the caller creates a placement of kind `work` in the store of #1776 (`agent_hub/runplace/store.py`: source, target, ticket, lease, state) and sets `hub.work_start.target` to the target.
- The answer is `{state: "placed", placement, target}`, and only to a runner that announced the feature `work.placed`; every other runner keeps today's answers, and the hub places no start on a target without the feature.
- Every judgement without a grant records `room_elsewhere` on the ticket, true when another candidate passed the tests of size, room and disk: a new column, its migration made with `scripts/new_migration.py`.
- `_ever_elsewhere` needs no `capacity.move` for a work start; `impossible` stays the answer only when no candidate can ever hold the disk.
- The docstring of the module and the comment in `_admit` lose "a session that cannot leave its device".
- The desired state of the target (`GET /v1/device/state`) lists its placements of kind `work` beside the `run_placements` of #1776, metadata only, measured against V1.

Stream (ADR-2020 D-2020-13):

- The frames of #1776 on `GET /v1/device/ws` get four kinds for calls: `call.open` (call ID, the kind of the call, its arguments, timeout and limit), `call.data` (input fragments), `call.out` (output fragments) and `call.close` (exit code, truncated).
- Fragments of at most 40 KiB with the credit window of #1776; the hub checks once that both ends belong to the placement, hands the frames on in memory and never stores or reassembles them (E-67).
- The frames are sealed end to end, as #1776 seals its workspace; where #1776 seals to a device key, D-2020-13's key pair per relay replaces it.

Runner, the session's device (source):

- `agent_runner/workvm/service.py` `HubLink.start_request` returns the state `placed` with its placement.
- `agent_runner/workvm/manager.py` `_central_start`: on `placed` no local `attempt()`; the work VM's record names the target and the placement, and the start waits for the target's report `started` within the queue's deadline.
- `Deps.shell_for(vm)` returns a `RemoteShell` for a placed VM, so every call through `shell(...)` works unchanged: `jobs.start_argv` of `workvm_exec`, `_wait`, `_kill`, `_jobs`, the `HELPER apply` of `push` and `_mirror`, the `HELPER pack` of `_sync` and `pack_into`, `packfile` of `fetch_file` and the browser helper.
- `release` of a placed VM ends its placement at the hub, and the target deletes the VM; `stop` keeps the disk on the target until `kept_until`; the mirror's manifests (`records.mirror`, `records.set_mirror`) stay with the source.

Runner, the target device, a new `agent_runner/workvm/remote.py`:

- `RemoteServer` obtains the VM of each placement of its desired state through `WorkVms._obtain` (slot, admission, `limactl`), sized by the target's class table.
- It runs a `call.open` only when its kind is one of the closed list (the shapes of `jobs.*_argv`, of `HELPER pack`, `apply` and `packfile` and of `browser_helper`) and its arguments match that shape; anything else is refused `call_refused` (the zero-trust check of ADR-820 section 3).
- It keeps the result of a call ID for the life of the placement and answers a repeated `call.open` of the same ID from it, so a lost answer never runs a command twice.
- Its idle pass treats the placed VM like its own, by the time of the last call it served; nothing new is decided on the device.
- `RemoteShell` maps an argv to its call kind, sends `call.open` and the input, collects `call.out` into `out` or memory up to `limit`, and returns the result type of `shell(...)`.
- Nothing new on macOS: frames over the WebSocket of `agent_runner/sync/ws.py` that the runner already holds, no process, account, sudo rule, file or lookup (D-2020-14).

The workspace keeps E-67:

- The source exports from the session's guest as today (`_export`), plans against the manifest (`sync.plan_push`) and writes the push archive (`sync.write_push_tar`); the archive is the input of `HELPER apply`, sent as sealed `call.data` frames.
- The hub passes ciphertext through a bounded buffer in memory and keeps no copy in any form; `workvm_sync` from the VM goes back the same way as the output of `HELPER pack`.
- A reassignment before the start repeats the transfer, never a command (ADR-1774 section 1 point 6).
- The archive does not travel whole when the target holds parts of it (`agent_runner/workvm/pieces.py`):
  - The source names the contents of the archive by their SHA-256 (`pieces.have`), sends the missing ones compressed in batches (`pieces.put`) and then the recipe (`pieces.apply`), from which the target builds the same archive for `HELPER apply`.
  - Each batch is a call of its own, so a transfer that broke off goes on with what is missing.
  - The target keeps the batches per task, sealed with the task's key, for the next VM of the task on it; the wipe of the task removes them, and no task learns what another one holds.
  - A target without these calls refuses the first one, and a content that went is reported before the VM saw anything: in both cases the archive goes whole.

Tests:

- `tests/platform/hub/capacity/test_work_start_placed.py`, first part: a caller whose disk is full and another device with room gives `placed` there; a caller with room but more occupied than another device is not preferred; a subagent's start is placed; `ci` stays pinned.
- `tests/platform/hub/capacity/test_work_start_placed.py`, second part: a runner without the feature gets today's answers; `room_elsewhere` is recorded; `impossible` only when no device can ever hold the disk; no `rebalance.consider`.
- `tests/platform/hub/capacity/test_work_start_placed_timing.py`: `POST /v1/device/work-start` at production volume (300 devices, 200,000 tickets), before and after, every call and statement within its maximum, its `COMMIT` included (ADR-1191 section 6).
- `tests/platform/runner/workvm/test_remote_shell.py`: `RemoteShell` and `RemoteServer` over an in-memory stream: exec, wait, kill and list; `push` and `workvm_sync` from the VM byte for byte with file modes; `limit` and `truncated`; a call outside the list refused; a repeated call ID run once; the hub's side sees ciphertext only.
- An end-to-end test like the one of #1776, each device a process on the real hub over the device socket: a session on A whose disk is held by two work VMs of 50 GiB gets its work VM on B.
- In it `workvm_exec`, `workvm_output` and `workvm_sync` both ways give the same outputs, the same workspace with its uncommitted changes and modes and the same records as the same scenario forced onto A; a B that refuses hands the start to C, and every command runs once.
- After the release: the tickets of kind `work` of `hub.work_start` that waited more than 60 seconds or got no grant while `room_elsewhere` was true are zero.
- Measured with `SELECT count(*) FROM hub.work_start WHERE kind = 'work' AND room_elsewhere AND created_at >= <release> AND (granted_at IS NULL OR granted_at - created_at > interval '60 seconds')` on the hub's database (`FIGURE_SQL` of `tests/platform/hub/capacity/test_work_start_room_elsewhere.py`); the same statement over the time before the release gives the figure to compare.

## Work in progress elsewhere

The packages above take up this work instead of repeating it.

State of the pull requests read on 2026-12-23 at `develop` 614fd22 and on 2026-12-24 at `develop` 0081b9a, #1894, #1963, #2160, #2167, #2232, #2233 and #2579 at `develop` f75018a, #2233, #2234 and #2651 at `develop` 1f1aa14, #2579 at `develop` 003f945; a pull request named merged has its merge commit on develop, and the owner of an open one is the task whose session its title names.

- The packages of this inventory merged since 2026-12-22: #2019 (ML-01), #2031 (ML-02), #2109 (ML-03), #2230, #2470 and #2564 (ML-04), #2231, #2579, #3200, #3292, #3342, #3348 and #3376 (ML-05), #2235, #2336 and #2885 (ML-06), #2058 (ML-14), #2232 and #2651 (ML-15), #2233 (ML-16), #2046, #2466 and #2965 (ML-17),
  - #2097, #2142, #2172, #2236, #2804, #2802 and #2806 (ML-18), #1776 (ML-19), #2098 and #2171 (ML-20), #2059 (ML-21) and #2139 (ML-22); their packages name the commits.
- ADR-1932 section 2 and section 3: the gates RG-01 to RG-04 leave the runner (WP-29); #1938 (WP-29a), #1939 (WP-29b) and #1967 (WP-29c) are merged; the minimum rises for VM operation only, which is all the launcher does.
- runner-coordination-inventory.md P1 to P12: P3 (#1968, with its follow-up #2084), P9a (#1965) and P9b (#1970) are merged; P11a and P11b take the CI controller off the device, and #2009, which changed the controller meanwhile, is merged.
- runner-logic-inventory.md WP-00 to WP-34: WP-00 (#1966) is merged.
- ADR-1774: #1776 (merged) places every test run on the least loaded eligible device behind the switch `placed_test_runs` and streams its sealed workspace and result over the device sockets; it is ML-19, and what is left of it is named there.
- ADR-1774 V5: #1845 placed a subagent's VM by the central order alone and let a child wait without a device; it was merged and then reverted on develop by #2036 (d5d3322), and #2046 (merged) brings it back behind the switch `child_anywhere`; ML-17 is #2046 with the acceptance and four open points (state of 2026-12-24); since then #2965 (merged, `develop` 457deb2) closed point (a) (see ML-17).
- The device state's children (#1894, merged, `develop` 0a5f080, also the repair of the violation V1) go into ML-18.
- Pull request #1865 (disk use of every VM) and #1849 (a hard lifetime of every test and CI VM) are merged; #1865 changes the runner's VM handling that ML-09 moves.

The dependencies of the packages, read on 2026-12-23 in their inventories and on develop 614fd22; the pull requests of P8 and of the violations read again on 2026-12-24:

- WP-01, WP-02, WP-03, WP-04, WP-05, WP-06, WP-07, WP-10, WP-11, WP-13, WP-20 and WP-34 (runner-logic-inventory.md): each `planned`, and no open pull request builds one of them.
- Of their files `tests/platform/runner_decisions/<package>.json`, WP-03 (16 to 15, #1046), WP-11 (17 to 16, #1042) and WP-20 (22 to 19, #1397) have a lower ceiling than at the inventory's start (e6999e0).
- Their common foundation WP-00 is merged (#1966); WP-LOAD and WP-SUB are tasks of their own.
- P8 (runner-coordination-inventory.md): partly built.
  - First slice: #2178 (merged, `develop` a07378f) compares the outcomes of covered links from the hub's state behind the switch `pr_outcomes_compare` and books nothing, so `P8.json` keeps its entries.
  - Second slice: booking those outcomes from the hub's state, #2242 (merged, `develop` b65a759).
  - Left after it: the review facts and the instruction of an obligation from the hub, the links of other repositories (D-2) and the removal of the device's round.
- P10, P11a and P12: not built, their files `P10.json`, `P11a.json` and `P12.json` unchanged since 2026-12-15; P10 and P11a wait for the owner's decision D-1; no open pull request builds them.
- P9: P9a and P9b are merged; `P9.json` keeps the watch (`github_pr_watch`) and `github/pullbatch.py`, and nobody builds that rest.
- P11b: not built (the CI job queue on the hub, WP-20); no open pull request builds it.
- ADR-538 P4: built in parts on develop (among them #1371, #1384, #1412, #1418, #1462 and #1846, and the container mode of the logins #1860); no open pull request is titled for its rest.
  - It is the package that takes the GitHub operations, the checkouts among them, off the runner devices (ADR-538 section 7 step 5); read on 2026-12-27 at `develop` 90ac40e.
  - The owner approved the activation of the central executor on the hub host on 2026-12-21 (#1962, `develop` 58ac228, [central-executor.md](runbooks/central-executor.md) §2), and §13 of that runbook is the order of the activation in production.
    - That is the authorization; whether the executor is enrolled, certified and acting in production today was read from these texts only, not checked against production.
  - Still no operation type runs there: the executor ends every operation handed to it as not executed (`agent_runner/central/execution.py:24`, `NOT_EXECUTED` at line 87).
  - The session device's side is not wired: nothing calls it (`agent_runner/central/session.py:43`), and no runner announces `central.handover` (`agent_runner/sync/ws.py`, `CENTRAL_FEATURES`), so every GitHub operation still runs in the session device's runner.
  - Left, as ADR-538 section 4b point 8 names it: the task owner from a source the executor trusts, the `operation.params` event, and the archive channel of sessions for the workspace types.
  - Left, as `agent_runner/central/session.py:43` names it: the wiring of the hand-over into the pipeline of 05-runner.md section 12.
- ADR-538 section 4c (the image builds of the CI controller's loop, part of P4): built (#1396, #1397, #1419, #1449, #1461); ML-05 builds on it.
- ADR-538 P5 (central platform key), P6 (strip) and P7 (sealed content, section 4a): not built; no open pull request builds them.
- The violations of the hub call inventory that ADR-1776 section 8 names; since its amendment of 2026-12-27 none of them is a condition for widening `placed_test_runs`:
  - V23 (#2160): closed unmerged on 2026-12-24 by the owner's decision that every commit stays durable, and not repaired by the owner's instruction of 2026-12-27.
  - V66 (#2167): closed unmerged on 2026-12-24 by the same decision; the entry stays open and is not repaired.
  - V1 (#1894): merged (`develop` 0a5f080); the entry stays a violation until a run of CI measures it within the bound.
  - V7: its call `POST /v1/tasks` after a restart was worked on by #2161 (merged, `develop` 88075dd) and stays open at priority 1 until a run on the release runners.
  - V7's other finding, the access decision at 1,000 candidates: its repair option is #1963 (open draft).

## Limits of this inventory

- It lists what the code of this repository installs or runs on macOS and what was seen on the device of the stall; what an operator installed by hand beyond that is not known here.
- The counts of processes and call sites are those of 5c5a013 and change with every pull request to `src/agent_runner`.
- The figures of the placement section are those of 2026-12-22 (the hour from 13:00 UTC and a window of two hours that day); they show the size of the deviation, not a measurement of a fix.
