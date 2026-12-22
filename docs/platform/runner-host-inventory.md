# The macOS of a runner device: inventory and moves

Status: working basis, 2026-12-22, read at `develop` 5c5a013.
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
| Daemon tasks of the runner | `<area>/tasks.py:TASKS`, `supervisor.py` | 42 asyncio tasks in the runner process | by class, next rows |
| Tasks of class `execution:VM` | runner-coordination-inventory.md, "Daemon tasks" | `vm-pool`, `vm-idle`, `vm-class`, `workvm`, `workvm_health`, `workvm_disk`, `mac` | launcher (start, stop, delete, report); choices hub (WP-01, WP-03, WP-05) |
| Tasks of class `execution:session` | runner-coordination-inventory.md, "Daemon tasks" | `operations`, `prompts`, `guestlink`, `subagents`, `agent_liveness`, `model_fallback`, `usage_merge` | in VM (guest) and hub (ML-06, ML-11) |
| Tasks of class `execution:support` | runner-coordination-inventory.md, "Daemon tasks" | `sync`, `ws`, `inbox`, `reconcile`, `requests`, `retention`, `metrics`, watches, `billing_meter` and more | launcher report (load, capacity, health); the rest hub |
| Tasks of class `credential` | runner-coordination-inventory.md, "Daemon tasks" | `operator_subscriptions`, `quota`, `model_relay`, `dfx_keys` | hub (central executor, ADR-538 P5 to P7) |
| Coordination tasks | runner-coordination-inventory.md, "Daemon tasks" | `github_*`, `telegram`, `contexts`, `ci` | hub (P3 to P12) |
| Maintenance daemon | `install/daemons.py` `maintenance_plist`, `install/root.py` `maintain` | LaunchDaemon `swiss.dfx.agent-runner.maintenance`, root, every 15 minutes | removed; updates by the release (ADR-2020 section 5) |
| Updates of an own device | `install/update.py` | root downloads, `installer -pkg`, store clone, way back | removed; owner for own devices (O-2020-4) |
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
| Release layout | `scripts/release/runner_update.py` `RELEASE_BASE` | bare clone, worktrees, `.venv` per release | removed; one signed binary |
| LaunchDaemon plists | `install/layout.py`, `ci/install.py` `PLIST` | four plists in `/Library/LaunchDaemons` | install: one plist of the launcher |
| Host prerequisites | runbook runner-installation.md section 1 | Python 3.12, PostgreSQL binaries, Node.js with npm, the repository | removed; Lima stays, pinned |
| Logs | `service.py`, `install/daemons.py` | `runner.out.log`, `runner.err.log`, `maintenance.log`, unbounded | launcher: one log of fixed size (L9) |

## Periodic jobs

| Item | Where | Today on macOS | Target |
|---|---|---|---|
| Maintenance round | `install/daemons.py` `MAINTENANCE_INTERVAL_S` | every 900 seconds, root | removed |
| Watcher round | `workvm/firewall.py` `WATCH_SECONDS` | every 2 seconds, root, starts `pfctl`, `warp-cli`, `route`, `pkill` | owner (O-2020-2); target none |
| Boundary check of the runner | `workvm/manager.py` `guard_pass` | every minute, six `pfctl` reads | removed |
| Metrics sampler | `metrics/tasks.py` `INTERVAL_S`, `metrics/probes.py` | every 15 seconds, `top` twice, `vm_stat`, `df`, `netstat`, `sysctl`, `lsof`, `ps`, `nettop` | launcher report by system calls only (no process) |
| Volume look | 13-work-vm.md section 6.1 | every minute, every 10 seconds while away, `diskutil list` | launcher report (statfs, no process) |
| Supervisor rounds | `supervisor.py`, the 42 tasks | their own periods inside the runner | by class (Processes and daemons) |
| Heartbeat | `sync/`, E-71 | every 15 seconds with the load | launcher report (section 3 point 4) |

## Directory lookups on the host

Every place where code that runs on macOS looks up a user or a group, directly or by a process that does.
Pull request #2019 removes the ones of the runtime per VM call first (ML-01); the target of every row is that it is gone with its module.

| Item | Where | Lookup | Target |
|---|---|---|---|
| Account of the runner | `host.py` `lookup_account` | `pwd.getpwnam` | removed |
| Groups of the runner | `host.py` `account_groups` | `grp.getgrgid` | removed |
| Current user | `host.py` `Host.user` (default) | `getpass.getuser` | removed |
| Boundary status | `workvm/service.py` `boundary_status` | `/usr/bin/id -u <account>` | removed (ML-01 first) |
| Slots installed | `workvm/service.py` `installed` | `/usr/bin/id -u <slot account>` | removed (ML-01 first) |
| Account of a UID | `workvm/service.py` `_account_of` | `pwd.getpwuid` | removed (ML-01 first) |
| Every work VM call | `workvm/shell.py` `SlotCommand.prefix` | `sudo -n -u <slot account>` resolves the account | removed (L6) |
| The wrapper per `limactl` call | `workvm/accounts.py` `wrapper_script` (line 270) | `/usr/bin/id -un`; #2019 makes it a numeric `id -u` compare | removed (L6) |
| Watcher kill of the slots | `workvm/firewall.py` `watch_script` (lines 449, 474) | `pkill -KILL -u <account>` per slot, every 2 s while the hook or order is lost | ML-07, owner (O-2020-2) |
| Owners at install | `workvm/accounts.py` `create_commands` (line 180), `workvm/cli.py` (line 509) | `install -o <account>`, `chown <account>` by name | removed (L6) |
| Uninstall as root | `lifecycle.py` `_uninstall_as_root` | `sudo -u <account>` | removed |
| Install of work VMs | `workvm/cli.py` `_uid`, `_ids`, `_group_gid` | `id -u`, `dscl` reads | removed |
| Stop of slot processes | `workvm/cli.py` `_stop_slots` | `pkill -u <account>` | removed |
| Owner of an own device | `install/owner.py` `DSCL`, `install/runnerctl.py` | `dscl`, `sudo -u <owner>` | owner (O-2020-4) |
| CI account | `ci/install.py` `DSCL` | `dscl` reads and writes | removed with P11a and P11b |
| Login profile | `login/profile.py` `install_steps` | `sudo -u <user> -H` | hub (central executor) |
| Login container group | `login/container.py` `own_account` | `grp.getgrgid` | central executor's Linux host only, no runner device |

## Process starts on the host

- Most helpers of the running runner start through `spawner.py` (`posix_spawn`, never `fork`).
- The starts that stay on `subprocess` and `fork` (the docstring of `spawner.py`, lines 36 to 41): `vm/tasks.py` `start_build`, `login/pty.py`, `contexts/offload.py` (the workers of `multiprocessing`), the cluster's `initdb`, start and stop (`store/cluster.py`, `agent_cli.pg`) and the Playwright driver (`login/sandbox.py`).
- Count at 5c5a013: 46 lines in 28 modules, with `grep -rEn 'subprocess\.(run|Popen|check_output|check_call|call)\(|create_subprocess_exec\(|spawner\.(run|spawn|popen|start)[a-z_]*\(' --include=*.py src/agent_runner` (`grep -rEl` for the modules).
- The modules, first part: `admission.py`, `central/external.py`, `dfxdebug/hardware_key.py`, `doctor/checks.py`, `hardware.py`, `host.py`, `install/root.py`, `install/system.py`, `login/container.py`, `login/profile.py`, `login/pty.py`, `mac/box.py`, `mac/cli.py`, `mac/restore.py`.
- The modules, second part: `metrics/probes.py`, `profiling/host.py`, `selfcheck/check.py`, `spawner.py`, `store/cluster.py`, `terminal/requests.py`, `vm/golden.py`, `vm/lima.py`, `vm/tasks.py`, `workvm/browser_live.py`, `workvm/cli.py`, `workvm/service.py`, `workvm/shell.py`, `workvm/volume.py`.
- Modules that start a process only through such a helper (an injected `run`, `Host` or `System`) are not in that count; the programs list covers them.
- The programs they start on macOS: `limactl`, `sudo`, `ssh`, `ssh-keygen`, `tmux`, `launchctl`, `pg_ctl`, `initdb`, `diskutil`, `pfctl`, `id`, `dscl`, `pkill`, `visudo`, `installer`, `pkgutil`, `cp`, `du`, `stat`, `lsof`, `pgrep`, `ps`, `top`, `vm_stat`, `df`, `netstat`, `sysctl`, `nettop`, `system_profiler`, `osascript`, `tmutil`, `sfltool`, `logger`, `nc` and the login programs.
- Where the less obvious ones start: `top` in `admission.py`, `system_profiler` in `hardware.py`, `ssh-keygen` in `workvm/accounts.py`, `osascript`, `tmutil`, `sfltool`, `logger` and `pkgutil` in `install/root.py`, `nc` in `mac/screen.py`, `stat` in `install/owner.py`, the metrics programs in `metrics/probes.py`.
- `docker` starts only on the central executor's Linux host (`login/container.py`), never on a runner device.
- The watcher of the packet filter starts `pfctl`, `warp-cli`, `route` and `pkill` every 2 seconds as root, outside the runner.
- Target: the launcher starts only `limactl`, at most 4 at a time and 60 per minute (ADR-2020 L2); everything else is gone from macOS with its module.

## Outside this repository

Seen on the device of the stall, not installed by this repository; ADR-2020 O-2020-1 decides them.

- The operator's metrics exporter.
- The Cloudflare client of E-10 (13-work-vm.md section 6.3).
- Scripts of the operator.
- Remote login (SSH) and the operating system itself (A25 point 4).

## Work packages

Each package is one pull request; production keeps working after each, in this order.
"Release first" says whether a release must bring the devices first (E-89, [platform-release.md §1.2](runbooks/platform-release.md#12-a-release-that-raises-the-runner-version)); "Owner" says whether the package waits for a decision of ADR-2020 section 9.

- Package: ML-01
  - Title: The first safeguard in today's runner: no directory lookup and bounded process creation per VM call
  - Covered by: pull request #2019
  - Depends on: none
  - Release first: yes, a runner release; no raise of the minimum
  - Owner: no
- Package: ML-02
  - Title: launchd limits for today's daemons: `HardResourceLimits` of processes and files of the runner and the watcher, so a runaway hits its own limit before macOS's
  - Depends on: ML-01
  - Release first: yes, a runner release and `workvm install` on each device
  - Owner: no
- Package: ML-03
  - Title: The launcher's contract and the hub's side: order, result and report schemas, the device routes and the hub's order queue per device, behind a switch that is off
  - Depends on: none
  - Release first: no, the hub only
  - Owner: no
- Package: ML-04
  - Title: The launcher program with the limits L1 to L10 and their tests (ADR-2020 section 6), built and signed by the release, installed nowhere
  - Depends on: ML-03
  - Release first: no
  - Owner: no; the language is D-2020-1
- Package: ML-05
  - Title: Images are built in a build VM the hub orders and fetched by their digest (`vm/golden.py`, `workvm/image.py` leave the device)
  - Depends on: ML-03; with ADR-538 section 4c and WP-02
  - Release first: yes
  - Owner: no
- Package: ML-06
  - Title: The guest speaks to the hub itself: control, jobs, outbox and results of a VM no longer pass the runner (`guestlink/client.py`, `workvm/shell.py` `VmShell`)
  - Depends on: ML-03; with ADR-538 section 4a, WP-10, WP-11 and the gaps of ADR-1774; may be split by VM kind
  - Release first: yes, golden, runner and hub
  - Owner: no
- Package: ML-07
  - Title: The network boundary of the VMs without slot accounts, rehearsed on a test device, loaded once at installation, no watcher process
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
  - Depends on: ML-05, ML-06, ML-08; WP-03, WP-04, P11b (WP-20); open pull requests #1776, #1845 and #1849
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

Devices of an organization and the controller of dedicated Macs get no package until O-2020-4 is decided.

## Work in progress elsewhere

The packages above take up this work instead of repeating it.

- Pull request #2019: ML-01.
- ADR-1932 section 2 and section 3: the gates RG-01 to RG-04 leave the runner (WP-29; pull requests #1938, #1939, #1967); the minimum rises for VM operation only, which is all the launcher does.
- runner-coordination-inventory.md P1 to P12: P3 (#1968), P9a (#1965) and P9b (#1970) are open; P11a and P11b take the CI controller off the device (#2009 changes it meanwhile).
- runner-logic-inventory.md WP-00 to WP-34: WP-00 (#1966) is open.
- ADR-1774: independent placement (#1776), the child VM's placement (#1845), the device state's children (#1894).
- ADR-538 P1 to P7: the credential functions leave the device; ML-11 does not wait for them, ML-12 empties macOS of them.
- Pull request #1849 (a hard lifetime of every test and CI VM) and #1865 (disk use of every VM) change the runner's VM handling that ML-09 moves.

## Limits of this inventory

- It lists what the code of this repository installs or runs on macOS and what was seen on the device of the stall; what an operator installed by hand beyond that is not known here.
- The counts of processes and call sites are those of 5c5a013 and change with every pull request to `src/agent_runner`.
