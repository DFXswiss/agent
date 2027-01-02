# Runbook: work VMs on a runner device

Work VMs (ADR-059, spec [13-work-vm.md](../spec/13-work-vm.md)) are isolated Ubuntu VMs a session requests to run
anything.
Inside, everything is allowed.
Outside, the runner device keeps them tight: slot accounts, a pf anchor and
egress only through the device's Cloudflare client.
This runbook covers setting them up, operating them, handling
faults and removing them.
Devices are named by role only.

**Today's state that [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) removes** ([KONZEPT E-96](../KONZEPT.md#e-96), 2026-12-22): the slot accounts, their group, sudo rule and `limactl` wrapper, the remount of their volume and the root watcher of the packet filter run on macOS today.
They go with the work packages of [runner-host-inventory.md](../runner-host-inventory.md).
On macOS only the launcher of ADR-2020 stays, as one account without sudo; the boundary of the VMs without slot accounts is open decision O-2020-2.
Install them on no further device beyond what this runbook installs today, and never extend them.

## Known limit of the per-account filter

Known limit of the per-account filter (rehearsal of 2026-11-24, decisions #34/#35): pf matches a slot by the
account of the packet's socket and does not attribute every packet; a packet it does not attribute matches none of
the anchor's rules and passes.
A continuous prober reached, intermittently and in every client state, a listening
port of the device over its loopback and over its site address.
A program in a work VM can therefore reach, with
single connections, the device's loopback services, the site network and - while the Cloudflare client is
disconnected - the internet with the site's address.
The operator decided on 2026-11-24 to run work VMs on this
filter all the same; a boundary by interface is left to a later package.
The unattributed guard (next section) narrows this limit; it does not remove it.

## Unattributed guard

The unattributed guard (spec 13 section 6.6) is part of every work VM installation, the same on every device; there is no option, setting or step per device.
It adds four rules to the end of the anchor.
pf gives a packet whose socket lookup fails the user `unknown`; the guard drops every such packet that opens a new connection (TCP SYN without ACK, every UDP datagram) to the blocked table, and every such packet on any interface but the tunnel.
Without a tunnel (the fail-closed anchor) it drops them on every interface.
It is part of every anchor file `workvm install` writes, so the watcher loads it at boot and on every tunnel change.

What it closes and what not:
- It closes the path of rehearsal finding #34 when the escaping packets had no attributed account, which is what pf's per-packet lookup gives when it fails.
- It does not close a packet pf attributes to another account, a flow whose pf state existed before the guard, the seconds after someone disables pf until the watcher enables it again, or traffic while the main ruleset lacks the hook (the watcher then stops the slot accounts).
- It is no boundary independent of pf: work VMs on it stay on the host's network stack.
- An independent boundary needs another structure: nested work VMs in a Linux host VM that forwards them only into its own tunnel, work VMs on separate hardware, or a network extension content filter (decisions KOR-29 #34).

Effect on the device's own services (the guard is not tied to an account):
- A device process whose new connection is not attributed loses that one packet: TCP sends the SYN again after about a second and pf looks it up again; a lost UDP datagram is repeated by DNS, NTP and DHCP clients.
- TCP replies and established TCP flows (no SYN), packets of an existing pf state, RSTs of the kernel, ICMP and inbound packets are not affected.
- An unattributed outbound UDP datagram is dropped whatever its flow, also a reply of a UDP service of the device, unless a pf state passes it; its sender or client repeats it.
- New connections the host forwards for others on a non-tunnel interface (Internet Sharing, a VM on a vmnet bridge) are dropped; a runner device runs no such forwarding.

How it arrives (no step by hand):
- The release that brings the guard changes the code of the work VM installation, so on every device with work VMs it restarts the runner and then runs `workvm install` (platform-release.md §2).
- The runner's restart ends its work VMs as every restart does.
- Between the restart and the install the new runner's check finds the older anchor without the guard (`anchor_mismatch`): it starts no work VM and answers requests "not ready" (fail-closed).
- `workvm install` writes and loads the anchor with the guard and ends `result=ok` only when the loaded anchor matches (`verify`); the runner offers work VMs again within a minute.
- An install that fails keeps the device fail-closed with the alert `workvm_boundary` (§5).
- A release that goes back to a runner without the guard runs that runner's `workvm install` the same way; until then its check finds the guard it does not know (`anchor_mismatch`), fail-closed as well.

Check on a device: `grep -c 'user unknown' /etc/pf.anchors/agent.workvm` shows 4, `sudo pfctl -a com.apple/000.agent.workvm -sr | grep -c 'user = unknown'` shows 4 while the client is connected, and `agent-runner workvm firewall check` shows `ok=yes internet=yes`.
While the client is disconnected the loaded anchor shows only 2 such rules: pfctl's optimizer leaves out the two table rules, which the rules for every interface cover, as it leaves out each slot's lo0, table and port 25 blocks before the slot's final block; `firewall check` accepts exactly these omissions and no other.

Hardware validation before the release (a test device outside the fleet, with the client and no work VM installation; once per macOS and client release, like §2):
1. Install the release under test with one slot account as §2's rehearsal does (`AGENT_RUNNER_VM_PREFIX=reh-` and the memory reserve as in `host-rehearsal.sh`).
2. Fixtures: a TCP listener and a UDP receiver on the loopback, on the site address and on a second LAN host; each counts what it receives.
3. Run `images/workvm/continuous-probe.sh --port <listener port> --site-address <site address> --duration 1800` as the slot account and inside a work VM of it; it must print no `hit` line.
   Beside it send UDP datagrams in a loop as the slot account (`nc -u -w 1`) to the three UDP receivers and TCP connects to the LAN host's listener; the receivers must count nothing.
4. Read the counters of the guard (`sudo pfctl -a com.apple/000.agent.workvm -vsr`): their evaluations rise while the prober runs; a counter alone never proves coverage, only a prober without hits beside it.
5. Tunnel transitions: disconnect and reconnect the client and restart its service while the prober runs; no hit, `workvm firewall check` ok again within a minute, `egress-check.sh --disconnect-test` passes.
6. Control and host: the runner account's connection to the slot's pinned SSH port, a runner's hub connection, name resolution, an address renewal of the LAN interface and a reboot (then `after-reboot-check.sh`) all work, with the guard still loaded after the reboot.
7. Upgrade: install the previous release first, then the release under test; `firewall check` shows `anchor_mismatch` in between and `ok=yes` after the install.
8. `workvm uninstall` and compare with the saved state.
   Keep the logs and counters; a single hit on a fixture means the guard does not close the path on that macOS and client release, and the release does not go to the devices.

## 1. Preconditions
- Runner at a version with work VMs.
  Without the installation of §3 nothing changes: the device offers work VMs once
  their first slot account exists.
  There is no fixed number of work VMs any more (ADR-075 addendum 2): a former
  `AGENT_RUNNER_WORKVM_SLOTS`, `…_WORKVM_MAX_PER_TASK`/`_OWNER`/`_ORG`, `…_SESSIONS_PER_VM` or `…_MAX_VMS` in
  `runner.env` is ignored and named once at the start (`runner.config.ignored name=… reason=fixed_limit_removed`);
  remove it at the next change of the file.
- The hub is updated before the runner.
  An older hub refuses a work VM metrics sample, and with it the whole
  `metrics` item.
- A golden image with the work VM tools (`workvm_*`) and the topic `work-vm` of the session rules.
  Existing workgroup VMs
  keep their golden until they are replaced.
- The Cloudflare One client is installed and enrolled by the operator on the runner device, and
  `/usr/local/bin/warp-cli --accept-tos status` shows `Status update: Connected`.
  The platform never handles the
  client's credential or configuration.
- pf is managed by the client; the platform never loads the main ruleset (§3).

## 2. Rehearsal on a test device (once per client or macOS release)
Run as root on a test device that has the Cloudflare client and **no** work VM installation:
```sh
sudo AGENT_RUNNER=<path>/agent-runner images/workvm/host-rehearsal.sh \
  --runner-account <unprivileged account> --site-ip <public IPv4 of the site> --deadline-minutes 20
```
- The script installs one slot, runs every check, disconnects and reconnects the client, restarts the client's
  service, uninstalls, and compares the state with the state before.
- Each check prints a line `check=… result=pass|fail`; the script exits 0 only when every check passed.
- A timer uninstalls and reconnects the client by itself after the deadline, even if the operator's session breaks.
- Keep the log directory it prints.

## 3. Installation (root, runner device)
1. Plan; this changes nothing:
   ```sh
   sudo env <runner settings> \
     agent-runner workvm install --runner-account <runner> --plan
   ```
   Expected: `main_ruleset=untouched pf_conf=untouched … hook=ok`, exit 0.
   With `hook=missing` (the running main
   ruleset has no `anchor "com.apple/*"` as its first anchor line) stop here: the installation is refused.
2. The same command without `--plan`.
   It creates:
   - the APFS volume of the slot homes, without a quota (#1855: it shares the container's free space, the hub
     allocates by what the device measures), and its `/etc/fstab` entry by volume UUID, so it hangs at
     `/var/agent-workvm` after every restart (a volume that hangs elsewhere is mounted back, never added twice);
   - the slot accounts `<prefix>wvm00 …` and their group: as many work VMs of 1 core as the device's admission could
     admit - the RAM above `MEMORY_RESERVE_MIB` times the overcommit, at most 250 (ADR-059 addendum 4, amended
     2026-12-03 and 2026-12-26);
   - the `limactl` wrapper and the sudoers rule;
   - the anchor `com.apple/000.agent.workvm`, its template and the watcher's LaunchDaemon
     `swiss.dfx.agent-runner.pf`.

   The main ruleset and `/etc/pf.conf` are never changed.
3. Check:
   - `sudo pfctl -a com.apple -sA` lists `com.apple/000.agent.workvm` first;
   - `cat /var/run/agent.workvm.state` shows `ok utunN`;
   - `agent-runner workvm firewall check` shows `ok=yes internet=yes`.
4. Enable: run `agent-runner service install` and restart the runner.
   No disk setting is needed: `AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB` is retired (#1855; a device that still has it
   starts and ignores it), and `--quota-gib` of an older call is accepted and ignored (`step=quota action=ignored`).
   A device installed with a fixed number of accounts (e.g.
   4): run `workvm install` again; it adds the missing accounts.
   So does a device installed before DFXswiss/agent#3013, whose accounts were counted in VMs of four cores (32 GiB: 6 instead of 25).
   Until then it works with the accounts it has, and an update it starts itself adds none.
   Such a run ends the device's work VMs: the running runner knows only the accounts of its start, so with one account more the filter is no longer its own (`anchor_mismatch`) and no work VM starts until a restart.
   So run it only when the device may lose its work VMs, and restart the runner right after it whenever its line `step=accounts` says `created=` above 0.
   `workvm status` prints how many are missing; `workvm firewall check` stops at the first missing one and ends with 1, also while the boundary of the others holds.
5. Build the work image as the runner account: `agent-runner workvm image build` (about 2 minutes).
   The warm pool
   fills within a minute (`runner.workvm pool_ready … start_ms=`).
   Only while the hub's switch `warm_vm_pool` (`src/agent_hub/features.json`, ADR-1824) is on: off, the device keeps no warm work VM and logs `runner.workvm warm_pool state=off`, and the first request clones its VM.
6. Run the egress check and keep its output (addresses only):
   ```sh
   sudo images/workvm/egress-check.sh --account <prefix>wvm00 --site-ip <site IPv4> --disconnect-test
   ```

   **Update of an existing installation:** after updating the runner run the same command once more (without
   `--plan`; on a platform device the release command does it by itself whenever the installation's own code changed
   since the release it last ran with - and once on the device's first release -, without any quota,
   [platform-release.md §2](platform-release.md#2-a-runner-devices-side)); it
   keeps what exists and adds what a newer version needs (missing slot accounts, which need a restart of the runner, step 4; since HOT-25 the `/etc/fstab` entry; the
   output line `step=volume … fstab=added|present mount=ok|remounted`).
   `agent-runner doctor` warns
   `workvm_volume fstab_missing` until then.
   Check its exit code: since HOT-57 it ends with `result=ok` only after
   the reloaded watcher runs and the loaded anchor matches (`step=watcher state=ok egress=…`); otherwise exit 1 and
   `runner.error code=workvm_firewall_install name=<reason>` - new work VMs wait until the boundary holds again.
   After every installation by hand restart the runner when the number of slots changed, then prove it as the runner account: `agent-runner workvm prove` starts one work VM and deletes it, `state=proven`.
   A release does both by itself ([platform-release.md §2.5](platform-release.md#25-the-slots-and-the-proof-of-the-work-vms)): it installs before the new runner starts.
   With **more** slots than before the runner that runs on does not know the new rules either (`anchor_mismatch`): it starts no work VM until its restart (2026-12-26, every device).
   With
   fewer slots than before (`step=retired count=<n>`) the processes of the accounts beyond the new number were ended
   and the anchor blocks them; restart the runner right afterwards.
   Until it restarts it still counts the old slot
   number: its boundary check expects rules for slots the anchor no longer has (`anchor_mismatch`), so it ends
   its running work VMs at once and starts none (fail-closed; plan the shrink when no work VMs run).
   A restart of the runner alone, after the setting changed and before `workvm install` ran, does the same from the other side.
   An update the device started itself therefore asks before its switch: while the number shrank and a work VM runs, it begins none and ends with `workvm_slots_busy` ([platform-release.md §4](platform-release.md#4-faults)).
   When the runner already runs the release, it changes no slot number at all and ends with `workvm_slots_changed`.
   It looks at the slots alone, not at their ports: change `WORKVM_SSH_PORT_BASE` only while no work VM runs, and run `workvm install` by hand and restart the runner right afterwards.
   It never adds slots: after a setting that allows more, run `workvm install` by hand while no work VM runs and restart the runner right afterwards.

   What an update does to running work VMs (HOT-57):
   - The pf boundary stays closed in every step: the new anchor is loaded fail-closed before the watcher is reloaded
     and stays loaded without the watcher.
     From that moment until the new watcher's first round (normally seconds, at
     most about 1.5 minutes with retries) the work VMs have no internet; their jobs and files stay.
   - While only the watcher is missing, the runner starts no new work VM but keeps the running ones for 3 minutes
     and checks again every 10 s; it offers work VMs again within seconds once the watcher reports `ok`.
   - When `install` ends with an error, what happens next depends on the reason:

   - Reason: `watcher_not_unloaded`
     - Running work VMs: launchd still knows the old watcher; while it runs (old script, new anchor files) they keep running, once it ended they go after 3 minutes without a watcher
     - Back without a person?: yes for the boundary: a running old watcher keeps it, an ended one is loaded again by the maintenance daemon; the new script comes only with the next `install` - run it again
   - Reason: `watcher_not_running`, `watcher_down`
     - Running work VMs: ended after 3 minutes without a watcher; those of sessions stay stopped with their files
     - Back without a person?: yes: launchd (`KeepAlive`) or the maintenance daemon (within 15 minutes) loads the watcher, the runner offers work VMs again within a minute; a watcher script that never runs needs `install` again
   - Reason: `anchor_mismatch`, `watcher_unhooked`, `watcher_unordered`
     - Running work VMs: ended at once (the watcher stops the slot accounts itself for the last two); those of sessions stay stopped with their files
     - Back without a person?: no: see §5

7. After a restart of the device (and once after the installation, as a baseline):
   `sudo images/workvm/after-reboot-check.sh --accounts <n> --prefix <prefix>`.
   It checks the volume mount, the
   homes and that each `lima/_config` belongs to its slot account (0700), the watcher, the anchor and the hook; exit 0
   only when all pass.
   A `lima_config_…` failure (an installation before HOT-18): run `workvm install` again.
   It gives
   `_config` to the slot accounts and creates a missing one.
   It refuses (`name=lima_config`) when `lima/` or `_config`
   is a symbolic link; remove the link by hand and run it again.

Sizing: a work VM has N packages of 1 CPU core, 2 GiB RAM and 15 GiB disk, 1 to 12 (every request names N as `cpus`, or a resource declaration does).
The hub caps the cores of one work VM per device (`decisions.workvm.max_size`, ADR-820; 8 by default): a platform operator sets it with `PUT /v1/platform/decisions` (`{"field": "workvm.max_size", "value": 12, "scope": "device", "device_id": "<device>"}`).
A value set for one device this way holds its test VMs and CI VMs too; the default does not: a test VM or a CI VM may have as many cores as the size table offers and the device physically has.
The size of the session-VM warm pool and the golden is the hub's `decisions.vm_size` likewise.
An older device configuration with `AGENT_RUNNER_WORKVM_MAX_CPUS`, `AGENT_RUNNER_WORKVM_MAX_SIZE`, `AGENT_RUNNER_VM_POOL_CPUS`, `AGENT_RUNNER_VM_CPUS` or `AGENT_RUNNER_VM_MEMORY_MIB` keeps starting: the values are not read, the daemon names them once at its start (`runner.config_moved`) and reports `runner.alert config_moved`; set the value at the hub and remove the variable.
`AGENT_RUNNER_VM_DISK_GIB` is no longer read (`runner.config_ignored`): every VM has 15 GiB disk per core, and a golden built from now on has the disk of one package, which each clone grows.
Work VMs share the RAM
budget with the workgroup VMs through the device's one admission (05-runner.md §3.8): the kind with the fewest active
instances goes first (sessions or work VMs; `agent-runner status`: `runner.status.admission`), and idle work VMs are
stopped when a workgroup VM needs their RAM; running work is never ended for it.
The CPU is judged by the cores really
idle (Release 44, HOT-50): a session needs 1 idle core, a work, browser, test or CI VM leaves the host's reserve of
about 1–2 cores and 1 core for a session's start (`AGENT_RUNNER_CPU_LOAD_MAX_PERCENT` sets that reserve when set; it
replaces `WORKVM_CPU_LOAD_MAX_PERCENT`); the host
reserve is the host's base need of 4 GiB plus about 0.2 GiB per VM (05-runner.md §1.3.1), unless
`AGENT_RUNNER_MEMORY_RESERVE_MIB` replaces the base need.
There is no disk quota of the work VMs (#1855): the device reports what its disk really has free, and the hub alone
decides whether a VM's disk fits.

### Moving the slot homes off a volume with a quota (#1855)

diskutil has no command that removes the quota of an existing volume, so a volume made before #1855 keeps it until
its content moves to a volume without one, with supported commands only (`agent_runner.workvm.unquota`):
1. Plan (read-only): `sudo env <runner settings> agent-runner workvm unquota`.
   It prints `runner.workvm.unquota.plan action=none|blocked|ready` with the quota, what the homes hold
   (`allocated_bytes`: the blocks the VM disks really hold, as the sparse copy writes them) and the container's free
   space; `blocked` names every reason (`busy:<accounts>`: slot accounts that still run a VM, Lima or any other
   program; `open:<processes>`: processes of any account that hold a file open below the homes; `space`: the container
   cannot hold the copy and 1 GiB; `leftover`: a volume or the journal of an earlier run).
   macOS's per-user services, which stay in an idle slot account for days after its VM stopped (`distnoted`,
   `cfprefsd`, `lsd`, `secd`, `mdworker_shared`), are no `busy`.
   They are `open` only while one of them holds a file open below the homes (for example `secd` its keychain).
   Such a file would refuse the unmount of the swap after the whole copy, so the plan blocks before the copy.
   For `open:` with only those names, end the per-user services of the idle slots: for each slot account that runs no
   VM, `sudo launchctl bootout user/$(id -u <slot account>)`, then plan again.
   Spotlight and fseventsd on their own entries at the volume root (`.Spotlight-V100`, `.fseventsd`) never block.
   The copy writes only those allocated bytes, never the apparent size of a disk.
   The plan also names the entries macOS keeps itself at the volume root (`skipped`, for example `.fseventsd`).
   They are neither copied nor compared, since the new volume has its own.
   Three more reasons block the plan: `special` (a socket, FIFO or device below the homes), `mount` (a volume mounted
   inside the homes) and `system_entry` (such a macOS name at the root that is no directory of root).
   A stale socket a stopped VM left behind is removed by a person before the run.
   Nothing is left out silently.
   A directory or entry below the homes that cannot be read stops the command with `scan` instead of being skipped.
   The source must be the one volume `AgentWorkVM`, mounted at `/var/agent-workvm` by its UUID; after a reboot
   without it the command refuses (`not_mounted`) and copies nothing.
2. Stop the work VMs: a running VM would change its disk during the copy.
   No slot account may run anything but its per-user services, and no process may hold a file open below the homes.
   A `pgrep` or `lsof` that fails, also one that cannot start or runs out of time, stops the command with the error
   `pgrep` or `lsof`; it is never read as idle.
   The sockets of a running VM (`ha.sock`, `ssh.sock`, `default_ep`/`fd.sock`) block the plan as `special`.
   Lima removes them when it stops the VM; a stale one is removed by a person (step 1).
3. `sudo env <runner settings> agent-runner workvm unquota --run`: a new volume without a quota at
   `/var/agent-workvm.open`, and the homes copied entry by entry with `copyfile(3)`.
   The new volume must hold nothing but macOS's own root directories owned by root.
   Anything else on it stops the command as `stage`, before anything is copied.
   A VM disk with holes is copied with `COPYFILE_DATA_SPARSE` and never with `COPYFILE_DATA`.
   So no hole is ever written as zeros, and a disk larger than the container's free space moves within its allocated
   bytes.
   Owners, modes, flags, times, ACLs, extended attributes and hard links are kept.
   Nothing is written over an existing entry.
   Before each file the container must keep the file's allocated bytes and 1 GiB free (`space`).
   After each file the copy may hold no more blocks than its source (`sparse_lost`) and must carry its metadata
   (`metadata`).
   An error of the file system stops the copy as `copy`.
   Then the copy is checked against a manifest of the source - every path with its kind, size, mode, owner, group,
   flags, modification time, link target, extended attributes, ACL, hard-link group and, for a file, its SHA-256
   (`verify`) - and checked again that the old volume still serves and that nothing uses the homes: no slot account
   runs anything but its per-user services and no process holds a file open below them (`busy`).
   Each of these stops before the swap: the old volume still serves, untouched, and the copy stays as
   `AgentWorkVMOpen` for a person to look at or remove.
   Before the first device, run the probe `scripts/probes/probe_unquota_copy.py` on a Mac: it runs the same copy
   between disposable volumes of its own disk image and touches nothing else.
   A volume of an external disk image ignores owners until `mount -u -o owners`; there the copy stops at `metadata`.
   The volumes of a device's internal disk keep owners.
   Then the journal `/var/db/agent-workvm-unquota.json` takes both volumes' UUIDs, and the swap runs by UUID: the new
   volume serves at `/var/agent-workvm`, the old one is kept as `AgentWorkVMQuota` at `/var/agent-workvm.quota`, and
   the `fstab` entry names the new one.
   The old volume is renamed while it still serves and only then moved; the new one is renamed at
   `/var/agent-workvm.open` and only then moved.
   diskutil renames only a mounted volume ("Volume must be mounted"), so no volume is renamed while it hangs nowhere.
   Every mount names its mount point, so nothing is mounted below `/Volumes`.
   A failure of any step of the swap, also of the `fstab` entry, restores the old volume at once and answers
   `restored`; when that restore fails too it answers `restore_failed` and keeps the journal: run step 5.
4. `sudo env <runner settings> agent-runner workvm install --runner-account <runner>`: the sudoers rule names the new
   volume's UUID; then start the runner.
5. Back, while the old volume is kept, and after `restore_failed`: `agent-runner workvm unquota --rollback` (no work VM
   running).
   It refuses with `busy` before any rename while a slot account runs anything but its per-user services, or while
   any process holds a file open on either volume: such a file would refuse an unmount half-way.
   For idle per-user services that hold a file, end them as in step 1 (`launchctl bootout`), then roll back again.
   It reads the journal and takes each step only where the volumes differ from the state before the swap, so it works
   from any step in between: the copy as `AgentWorkVMOpen` at `/var/agent-workvm.open`, the old volume as
   `AgentWorkVM` at `/var/agent-workvm`, the `fstab` entry naming it.
   A volume an interrupted swap left unmounted is first mounted where it belongs and renamed there.
   Data a work VM wrote after the swap stays on the copy.
   Then `workvm install` again.
6. Only after checking the new volume, a person removes the kept one: `sudo diskutil apfs deleteVolume
   AgentWorkVMQuota`.
   Nothing in the runner deletes a volume.

## 4. Operation
- `agent-runner workvm status` shows the slots, the accounts, where the volume hangs (`runner.workvm.volume
  mountpoint=… ok=yes|no`) and the boundary (`ok`, `internet`, problem codes).
- Work VMs are temporary.
  The runner tears a VM down:
  - when the session releases it;
  - after 10 minutes idle (`decisions.idle.workvm_s`): it is deleted with its disk, and the next command gets a fresh one (ADR-5898).
    No work VM stays stopped on a device: one a failure left stopped goes with the next pass, and the alert `agent-runner-workvm-stopped` names a device where one stays (§5).
    Slots in use:
    `agent-runner status` (`runner.status.workvm`) and the metrics `agent_runner_workvm_slots{state}` and
    `agent_runner_workvm_requests_waiting` (ADR-059 addendum 4);
  - when the session ends or the task closes;
  - when it restarts (no resume);
  - on a boundary failure (a watcher that is only missing: after 3 minutes, HOT-57) it ends every VM at once (`runner.workvm boundary_failed stopped=<n> deleted=<n>`).
    The work VMs of the sessions stay stopped with their files while the boundary does not hold; once it holds again a call starts one again, and the next idle pass deletes the others (13-work-vm.md §6.4, §7).

  No run is logged since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md); the session reads its output with `workvm_output`, and the runner's log names every deletion of a work VM with its reason (`runner.workvm deleted`).
- Monitoring: device → VM → session → work VM (CPU, RAM, disk, network, runtime).
  With slot accounts, the host
  values may be empty without root (decision MON-3); size, state and runtime are always there.
- **Operational check of every release** (owner, 2026-12-03: no session waits minutes for a work VM): on every
  device whose runner the release restarted ([platform-release.md §1](platform-release.md#1-what-one-release-does):
  a release that keeps the runner restarts none), 2, 5 and 15 minutes after the restart of the runner, `agent-runner doctor` must show
  `workvm_queue ok` (`empty` or `moving`); `fail stuck` means a work VM request has waited longer than 60 s. Its value
  names `granted_s`, the time since the queue last granted a request its VM (new, pool or resumed; `runner.sync_state`
  key `workvm_granted`); the release's preflight (`runner_update.py` `queue_moves`) lets a `stuck` queue with
  `granted_s` of at most 900 s pass as normal load (`release.preflight workvm_queue_busy`, ADR-953).
  Besides,
  the audit holds no `runner.alert` `workvm_start_wait` for the device since the restart (the runner log line
  `runner.alert workvm_start_wait workvm_id=… queue_s=… held_back=… outcome=…` names what held the start back:
  `slot`, `cpu`, `memory`, `disk` or `turn`, and whether it got its VM).
  Every start logs the same reason in `runner.workvm start_phases … held_back=`.
- **A task moves off a device short of room** (ADR-631, always: the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone, ADR-1284 - and a work VM start that has waited 600 s in its device's queue, or 60 s on a full device while another device is clearly less strained, moves its task to a device with room (ADR-953 decision 4, ADR-1284, `agent_hub.capacity.stuck`); the task's audit row
  `task.queue_wait` names each request or why the task stays): while a device is short - its capacity warning is on and a work start waits longer than 60 s there
  (`03-api.md` §4.6.2) -, the hub moves its tasks to a device with room (an idle one between turns, a turn that waits for its work
  VM and did nothing outside the platform yet by a cut and a repeat there), places new subagents there;
  a test run's VM the hub places by itself on the least loaded eligible device while the feature switch
  `placed_test_runs` is on (ADR-1776; its environments in `src/agent_hub/features.json`; while it is off a test run stays on its
  session's device, an open deviation of E-78 that ML-19 of `runner-host-inventory.md` names), and CI checks stay on
  their device (ADR-631, addendum of 2026-12-12).
  On the short device this shows as sessions ending `stopped` with `device_short` and their work
  VMs deleted with `session_ended`, a waiting request ending `device_short` (log `runner.workvm withdrawn task_id=…
  requests=… starts=…`), audit rows `task.moved`, and the note "Moved to … because … had no room" on
  the task page.
  That is by design, not a fault.
  A `workvm_start_wait` alert while another device has room means the
  task could not move (a turn with an effect outside the platform, a terminal attached, a dedicated Mac,
  the main orchestrator, a child busy on another device: 03-api.md §4.6.3, §4.6.5), the device answered `busy` to the
  cut of the waiting turn (the task then moves right after that turn, and the hub does not ask that turn again).
- The slot accounts follow what the admission admits (the RAM above the reserve times the overcommit, at most 250):
  a release that raises their number needs `workvm install` again as root; until then the daemon logs
  `runner.workvm slots_short installed=… possible=…` and uses the accounts it has.

## 5. Faults
- Symptom: Sessions answer "not switched on … on this execution device"
  - Meaning: not installed (no first slot account)
  - Action: §3
- Symptom: Requests wait ("capacity queue")
  - Meaning: RAM, CPU or disk short, or a request of a kind with fewer active instances waits (a start stuck for 600 s moves its task to a device with room, ADR-953; `task.queue_wait` of the task says why it stays) (`agent-runner status`: `runner.status.workvm memory_free_mib load_pct disk_used_gib`, `runner.status.admission`)
  - Action: by design; fewest active first.
    The hub moves the waiting tasks to a device with room (§4); a wait while another device has room names its reason in 03-api.md §4.6.3/§4.6.5
- Symptom: Sessions answer "not ready right now"
  - Meaning: no ready image, or the boundary check fails
  - Action: `workvm status`; `workvm image list`
- Symptom: `not_hooked` / state `unhooked`
  - Meaning: something replaced the running main ruleset without Apple's `anchor "com.apple/*"` first
  - Action: The watcher keeps the slot accounts stopped.
    Find what reloaded pf (the client's update, an admin), restore Apple's main ruleset, never with a hand-made rule.
    The watcher then opens by itself.
- Symptom: `not_first` / state `unordered`
  - Meaning: another child of `com.apple` sorts before ours
  - Action: rename or remove that child; report it
- Symptom: state `ok -` while the client shows connected
  - Meaning: the route of the work VMs' resolver does not go through `utunN`
  - Action: check the client's split tunnel; work VMs have no internet meanwhile (fail-closed)
- Symptom: `pf_disabled`
  - Meaning: someone disabled pf
  - Action: The watcher enables it within 2 s; find out who disabled it.
- Symptom: Alert `agent-runner-workvm-boundary`, `runner.alert workvm_boundary`, `doctor` `workvm_boundary fail`, `workvm status` `watcher_down`; sessions answer "network boundary … does not hold right now"
  - Meaning: the watcher's LaunchDaemon `swiss.dfx.agent-runner.pf` has not run for more than 3 minutes (no fresh `/var/run/agent.workvm.state`), or the anchor does not match (`anchor_mismatch`)
  - Action: `sudo env <runner settings> agent-runner workvm install …` again; it ends `result=ok` only with a running watcher and a matching anchor.
    The maintenance daemon loads an installed watcher again within 15 minutes by itself (not while `install` holds `/var/run/agent.workvm.lock`: `workvm_watcher=busy`).
    A watcher that runs but writes no fresh state, and `anchor_mismatch`, need `install` again.
    With `anchor_mismatch` the log line and `workvm firewall check` name the missing and the additional rules (`missing=… additional=…`, 13-work-vm.md §6.2).
    `anchor_unread` or `main_unread`: loads of the filter cut off five listings in a row; when it stays, find what keeps loading pf rules.
    By hand: `sudo launchctl bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist`.
- Symptom: `runner.workvm slot_unavailable`
  - Meaning: a VM of a slot beyond the daemon's slot number that `install` did not retire (an account lookup failed at the start, or the reserve grew without a new install); it may still run and stays counted
  - Action: restart the runner once the accounts are readable, or run `workvm install` again; the VM is then deleted.
    One the hub placed here is taken up again with its disk instead, unless the hub ended its placement (13-work-vm.md §12.2d)
    A warm pool entry of such a slot (`pool_slot_unavailable`) leaves the pool without Lima: its VM is no longer counted and is deleted as an orphan by the next daemon that has the slot
- Symptom: `runner.workvm volume_missing`, `doctor` `workvm_volume not_mounted`, `workvm status` `ok=no`
  - Meaning: after a restart the volume of the slot homes hangs elsewhere (an installation without the `/etc/fstab` entry)
  - Action: `workvm install` again as root (§3): it mounts the volume back and writes the entry; the daemon offers work VMs again at once.
    Until then the daemon holds the start reconciliation and the slot pass (`runner.workvm reconcile_held cause=volume_not_in_place`, `slot_pass_held cause=volume_not_in_place`): work VMs left from before the restart keep their rows, wait for the volume and are taken up again with their instances once it is back; they never stop the work VM task.
    A new start and the resume of a stopped VM wait up to 90 s for the volume (a tool call not); then a `workvm.request` is answered `workvm_unavailable` with the volume's sentence and a tool call that resumes a stopped VM the tool error `unavailable` ("The stopped work VM could not start yet: " and that sentence; log `runner.workvm unavailable cause=volume`);
    a stopped VM keeps its disk (`deletion_held step=resume` when its start found no instance or failed otherwise while the volume is away; with `cause=relist_failed` or `cause=instance_present` the answer says that the stopped VM could not be started yet and is kept, not that the volume is not mounted).
- Symptom: Alert `agent-runner-workvm-stopped` (gauge `agent_runner_workvm_stopped` above 0 for 5 minutes)
  - Meaning: a work VM that did its work is stopped and not deleted.
    Its deletion fails (log `runner.workvm delete_failed workvm_id=…`), the boundary or the volume of the slot homes is away (`deletion_held`), or the hub did not confirm the end of a VM it placed here (`disk_held`)
  - Action: nothing for a boundary or a volume that comes back: the runner repeats the deletion with every pass.
    A deletion that keeps failing names Lima's error in the same log line; repair that cause, and the next pass deletes the VM.
    The capacity of the device in `GET /v1/platform/fleet` names how many there are and the bytes they hold (`work_vms_stopped`, `work_vms_stopped_bytes`)
- Symptom: Alert `agent-runner-workvm-volume` (gauge `agent_runner_workvm_volume_ok` 0), log `runner.alert workvm_volume problem=…`, `runner.workvm volume_remount_failed`, sessions answer "disk volume of the work VMs is not mounted"
  - Meaning: the volume was unmounted while the device ran (seen 2026-12-04 on a runner device while macOS prepared an update: `com.apple.MobileSoftwareUpdate` unmounts and mounts volumes) and the daemon could not mount it back
  - Action: The daemon mounts it back by itself (`runner.workvm volume_remounted`, then `volume_restored`).
    `volume_remount_failed` on a device installed before this rule: `workvm install` again as root (§3), it writes the daemon's two `diskutil` commands into the sudoers rule.
    A locked (encrypted) volume needs a person: unlock it, then `sudo diskutil mount -mountPoint /private/var/agent-workvm <device>`.
    Keep automatic macOS update downloads off on hosts with work VMs.

## 6. Removal
```sh
sudo env <runner settings as installed> agent-runner workvm uninstall [--keep-volume]
```
- It stops every slot process, the watcher and its anchor, and removes every file of the installation, the accounts,
  the group, the wrapper, the sudoers rule and (unless `--keep-volume` is given) the volume.
- It then reports what is left: `result=ok` with exit 0, or `incomplete` with problem codes and exit 1.
- Stop the runner first, so it requests no new VM meanwhile; after the removal it offers no work VMs (no slot
  account).
- The client and its rules are not touched.
