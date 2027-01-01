# Runbook: golden image release

Scope: building, activating and retiring the golden Lima VM on a runner device
([05 §3.1](../spec/05-runner.md#31-golden-image), [§3.5](../spec/05-runner.md#35-lifecycle-rules), ADR-009, ADR-029).
Inputs live in the agent repository: `images/golden.yaml`, `images/versions.json` (pins), `images/provision/`,
`images/files/`, `src/agent_guest/` (contract of the build: `images/README.md`).

## When

- A change of `images/`, `src/agent_guest/` or the contracts the guest validates (any merge that touches them).
- A Claude Code version bump – only after the upgrade gate passed
  ([claude-code-upgrade-gate.md](claude-code-upgrade-gate.md)).
- A new Ubuntu cloud image or Node LTS pin in `images/versions.json` (URL **and** digest/sha256 change together).

## Build (on each runner device, as the runner account)

A release runs these steps on every platform device by itself, only when the image's bundle changed since the commit
it was built from ([platform-release.md](platform-release.md), phase images); the steps below are the way by hand.
A
build by hand on a platform device makes that device's record wrong: remove the image's entry from
`<base>/components.json`, and the next release builds it again.

1. Run the runner of the release commit: on a device installed from a checkout, update that checkout to it; on a
   platform device in the release layout, `current` must name it (a release switches it), and every command below runs
   as `<base>/current/.venv/bin/python -m agent_runner …` with the daemon's settings.
   `agent-runner doctor` must be
   green except `golden` (Lima ≥ 2.3, `vz`, store, hub).
2. `agent-runner image build` (optionally `--claude-version <V>`: must equal the pin, else the build refuses).
   The golden has the session-VM pool's size, the hub's `decisions.vm_size` (ADR-820), which the daemon keeps in the
   home after its first device state; on a device that has not received one yet the build refuses with
   `decision_missing decisions` before anything starts.
   The
   build creates `golden-build-<hex>`, provisions it, computes `exec-paths.json`, records `build.json`
   (`claude_version`, `guest_version`, `landlock_abi`, `exec_paths_sha256`, `built_at`, TUI start time), runs the
   smoke tests (guest services healthy, `claude --version`, no automatic package updates (step `updates`, HOT-60),
   sandbox self-test of 05 §4.5, TUI start under Landlock),
   stops the VM and renames it `golden-<claude>-<guest>-<yyyymmdd>`.
   Target < 2 min.
   Any failed check, or Landlock
   ABI < 4, removes the build; the previous golden stays `ready`.
   Lima errors are appended to
   `$AGENT_RUNNER_HOME/log/image.log`.
3. `agent-runner image list` – the new version is `ready`; exactly one golden is `ready` for new clones.
4. `agent-runner doctor` – `golden ok`, `landlock ok` (ABI from the build record).
5. When the Claude Code pin changed, install the same version on the host too
   ([runner-installation.md §1](runner-installation.md#1-prerequisites)) – legacy path of rule
   [E-62](../KONZEPT.md#e-62) until the strip of [ADR-538](../adr/538-a-runner-is-only-hardware.md), a stripped device
   has no Claude Code on the host: the subscription login runs it there;
   doctor's `login_cli` line then reads `result=ok detail=version` instead of `result=warn detail=version_mismatch`.
   A release on a platform device does this step as well, after the golden, on a host that has Claude Code and on a
   host of the legacy path without it (its login browser exists: `claude=installed_<V>`); only a stripped host stays
   without (`claude=absent`).

## Images built once by the hub's order (ADR-2020 D-2020-8, ML-05)

The build on every device above is today's state, which [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-8 removes.
The target: the hub orders one build per kind and commit, a build VM on any eligible runner device builds it, a central executor keeps it, and every device fetches it by its address and SHA-256, so a new pinned program needs a new image and no update of the devices.
Part 1 (the hub's side, switch `central_images` in `src/agent_hub/features.json`) is built; part 2 (the build VM's command, the executor's image store on its archive channel and the runner's fetch by digest) is not, so nothing below changes a device yet.

Release order of part 1, the hub alone:

1. Deploy the hub; the migration `20261223114500_vm_images` adds three empty tables - `hub.vm_image_build`, `hub.vm_image` and `hub.vm_image_executor` - and the indexes `launcher_order_image_delete` and `launcher_order_image_start` on `hub.launcher_order`.
   `hub.vm_image_executor` is a projection the job `images.loop` writes.
   In each pass the job verifies the central executors that keep images (a valid central certificate by the verified platform log, the feature `central.images`), records at most 32 of them with the time of that verification and drops the rest.
   Every request reads only that record, the executors verified within the last 90 seconds, so no request verifies a certificate or the platform log itself.
   Check: `agent-hub platform images --key-file <root key> --hub <hub>` answers `no image and no build` once the switch is on, and `404` while it is off.
   Way back: the previous hub; it never names the three tables, the two indexes serve no statement of it, and its occupancy and disk reservations count no image build.
2. With the switch on, `agent_hub.scheduler.occupancy.counts` runs one statement more (`IMAGE_BUILDS`); with it off, none.
   All twelve request paths that count the occupancy have their own timing scenes with the switch off and on, listed in `contracts/changes/ML-05.md` and `tests/platform/hub/images/occupancy_switch.py`.
   The entries V2, V7, V17, V23, V25, V33, V42, V48, M54, M71 and M-PR2142 of `docs/platform/hub-call-inventory` name their scenes; `PUT /v1/tasks/{task}/placement` has no entry, and its scene asserts every call within 100 ms, as the other four new scenes do.
   The scenes run in the heavy test runs of their directories (`tests/platform/heavy-suites.json`); `docs/platform/test-results.csv` holds the last result of each run, and figures of some scenes stand in V23 (switch off and on), V48 and M54 (switch off).
   The jobs that count it are no calls, as ADR-1191 section 3 says.
3. Switch `central_images` on in one environment (one line of `features.json`).
   Check: the hub's log names no `images.loop` line while nothing is ordered.
   Way back: the same line off.
   While it is off the routes are absent, the job runs nothing and nothing is counted or placed; the rows stay.
   Switched on again, the job's loss check reaches every live build in turn and ends or places again what went stale meanwhile.
4. Order a build only after part 2 is released: `agent-hub platform image-build --key-file <root key> --hub <hub> --kind golden --commit <sha> --task <fixed task>`.
   Until a device announces `vm.image_build` and an executor `central.images`, the build waits `waiting`, which `images` shows.
   Prerequisite: a device that builds reports complete measured disk figures in its capacity (`disk_container_free_mib` with its growth, each volume's free space with its growth, and the time `disk_measured_s`).
   The hub tells three cases apart (`ranked_device` in `agent_hub.centralbuilds.store`, `capacity.disk.judge`, `scheduler.diskroom.IMAGE_RESERVED_SQL`).
   No measured disk figure at all (none, or only the legacy room `workvm_disk_room_mib`): the device takes no build.
   When the job's pass places a build on no device and at least one device the placement would judge (online, `vm.image_build` announced, its class offers the build's size) is of this case, the hub logs `images.placement unmeasured build=<id> devices=<count>` once per pass.
   `images` then shows the build as `waiting (unmeasured_disk)`, also in place of an earlier reason such as `executor_lost`, and the next pass without such a device clears that reason.
   A build a device refused is the exception: it keeps `waiting (refused)`, and the same log line is written for it each pass.
   Every device that refused the build stays out only within the central builds' hold of a refusal, each counted from its own refusal (`hub.vm_image_build.refused` and `refused_at`), which no later pass moves: another eligible device takes the build at once, and a refusing device takes it again once its hold ended, also when it is the only eligible device (`contracts/changes/ML-05.md`).
   A device that holds an open grant of a start, or whose reported free RAM (`memory_free_mib`) does not cover the build VM beside everything the hub booked there, takes no build either; a runner that reports no free RAM takes none.
   With the switch on, a placed build's RAM counts for every other admission of RAM on its device (work starts, placed runs, placed work VMs, moves, children) until a heartbeat after the build VM started.
   Incomplete pairs (a volume's free space without its growth or the other way round, or the work volume's pair without the container's): the disk is judged `later`, so the device takes no build, but it is not counted as unmeasured.
   The build then keeps the reason it waited with before (none for a new build, else for example `refused` or `executor_lost`), only `unmeasured_disk` is cleared, and the hub logs nothing about it.
   Complete pairs without `disk_measured_s`: the device is judged by its figures less the hub's reservations, as a measured one, and takes a build when it has room.
   A promise the placement made stays whole on its device while the build is live: a build whose VM has not started always, and a started one until a heartbeat with complete figures and a `disk_measured_s` at least 60 seconds after its start; in none of the three cases is it released.
   In the first two cases that promise also blocks every other admission by disk on the device - no work start (it waits with the reason `disk`), placed work VM, placed run or session placement - until it reports complete figures again; in the third case they are admitted by its figures less the whole promise.
   Recovery: repair the disk measurement of the runners that should build (`agent_runner.vm.diskfit` measures it), and the next pass of the job places the build.
   An archive channel is usable only when it meets the four conditions of `agent_hub.images.store.usable_channel`, listed once in `contracts/changes/ML-05.md`: the form of an address, no query or fragment, a host to fetch from, and room for the complete address of an image.
   An executor whose reported channel is not usable serves no images: the hub logs `images.address unusable executor=<id> channel_length=<n> bound=2048` once per change of the channel (what a change is: `contracts/changes/ML-05.md`), places no build with it and sends its live builds back to waiting (`executor_lost`); recovery: the executor reports a usable channel.
   An executor that never reported a channel serves no images in the same way - no build is placed with it, its live builds go back to waiting with `executor_lost` - but the hub logs no warning for it; recovery: the executor reports its channel (its setting `ARCHIVE_URL`).
   An executor of part 2 sends a `stored` report again after `503 unavailable` with `Retry-After` (the kind's publications were held).
   A device of part 2 sends its `built` report of the same attempt again after `503 unavailable` with `Retry-After` (its launcher queue lock was held, or a delete of the image's digest was queued for it).

## The first golden with a boot key (ADR-538 step P3, part 1)

The release that brings the guest change `ADR-538-P3-boot-key` changes `src/agent_guest/` and `images/provision/`,
so it builds a new golden on every platform device by itself; no step by hand is needed, and no secret, key or
certificate is involved - the boot key is drawn inside each VM and never leaves it.
What the operator checks once per
device after that release (all read-only):

1. The build proved the library: its log holds the step `agent-golden: guest cryptography` and no
   `the guest agent cannot make its boot key` or `can reach /opt/agent-guest/crypto` (either one fails the build and
   the previous golden stays `ready`).
   The wheels are the `tool_wheel_cryptography_*`, `tool_wheel_cffi_*` and
   `tool_wheel_pycparser_*` pins of `images/versions.json`; moving one of them to a new version follows
   `images/README.md` and rebuilds the golden.
2. `agent-runner image list` names the new golden with a guest version at or above the one of that release, and
   `agent-runner status` (`runner.status.golden`) shows the VMs moving to it as their sessions rest (below, "Rollout
   to running workgroups").
3. In a VM of the new golden the library is root's alone and the control process runs with a key:

   ```sh
   limactl shell <vm> sudo stat -c '%U:%G %a' /opt/agent-guest/crypto          # root:root 700
   limactl shell <vm> sudo -u platform test -r /opt/agent-guest/crypto; echo $?  # 1
   limactl shell <vm> systemctl is-active agent-guest-control                  # active
   ```

   A control process that cannot load the library from that directory does not start and logs `agent-guest-control: bootkey_unavailable
   /opt/agent-guest/crypto` (`journalctl -u agent-guest-control`); the VM then answers no health check, so no session
   starts on it, and the remedy is a rebuilt golden (the build's own check of step 1 keeps such a golden from
   becoming `ready`).
4. A session started on the new golden has a key and one on an older golden has none - on the device, in the runner's
   store: `SELECT id, vm_id, boot_key IS NOT NULL AS has_boot_key FROM runner.session WHERE state NOT IN
   ('stopped','failed')`.
   Both kinds of session run as before: nothing uses the key for model access yet.

A VM of an older golden keeps working without a boot key and keeps the former path (ADR-538 §4).
The runner's minimum
guest stand is **not** raised by this release, so no VM is replaced for lacking a boot key; that raise, the central
model relay and the steps of an operator for them (a central executor, its certificate, the operator's secrets as
records) belong to the next part of P3 and to P2, and are described with those releases.
The way back is the previous
release: its runner ignores `boot_key` in the answer, and the column `runner.session.boot_key` stays unused.

## Operational test

The release's operational test runs as a task of the test account in a **test workgroup** (ADR-112): every task there
gets a fresh VM of the current golden that no other session shares, and the VM is deleted after the task.
Mark the
test account's workgroup once - `agent-platform wg placement --wg <wg_id> --vm-per-task on`, or on the workgroup
screen "Where tasks run" → "Test workgroup: a VM of its own per task" - and check it with `agent-platform wg placement
--wg <wg_id>` (`"vm_per_task": true`).
Without the mark the test runs in the workgroup's long-lived VM and may meet an
old guest.

## Rollout to running workgroups

No action needed.
The runner moves every workgroup VM of an older golden to the newest one as soon as none of its
sessions works (ADR-093 with addendum HOT-38): idle sessions are paused, the final checkpoints are taken, a VM of the
newest golden takes over and the sessions continue there from their checkpoints at their next prompt.
The new VM is left stopped until the first of them resumes, which starts it.
A VM without paused sessions gets no successor (`vm.golden_retired`, ADR-093 addendum of 2026-12-22): it is deleted,
and the workgroup's next session start makes its VM.
A VM whose guest
is below the runner's minimum (0.3.0) gets no new session once the new golden is ready.
Pool VMs of the old golden are
deleted and refilled.
Watch `agent-runner status` (`runner.status.golden`: VMs per golden; `runner.status.goldens
vms_unsupported=0`), the device dashboard (pool refilled, VM probe green) and the alert `agent-runner-vm-probe-failed`.
A VM that keeps its old golden says why on the workgroup screen (holds); `agent-platform wg vm-switch` moves one by
hand.

To rebuild one VM on the device on purpose (a broken guest, a VM set aside), run `agent-runner vm replace <vm_id>`:
the daemon pauses its idle sessions, takes the final checkpoints, stops it and deletes it within a minute - never while
a session on it works (the answer says how many do).
When paused sessions move, it first makes a fresh VM of the current golden and leaves it stopped until one of them
resumes there; a VM without paused sessions gets no successor (`vm.golden_retired`), and the workgroup's next session
start makes its VM.
Do not move an instance away by
hand: should it happen anyway, the runner deletes the VM's row at the next failed probe and rebuilds it
(`vm.instance_missing`, `vm.rebuilt` in the log); the sessions continue from their checkpoints.
A stopped VM has no probe: the runner notices its missing instance within a minute, in the next pass of task `vm-pool`.
It believes no listing that names none of its instances (`vm.listing_implausible`): check the Lima home then.
A lost VM without a waiting session is not rebuilt (`vm.rebuild_unneeded`).

From the request until it is carried out the VM takes no new session, so new placements cannot keep it busy.
To let a
VM drain without replacing it (an overloaded guest, a VM you want to look at once it is empty), close it for new
sessions with `agent-runner vm cordon <vm_id>`; the answer says how many sessions work, rest and are subagents there
now.
Nothing on the VM is stopped: new tasks go to other VMs, a resumed session leaves it when its checkpoint is
complete, a new subagent of a task on it goes to another VM while a resumed one stays on its own, and a session that finds
no other VM stays there rather than failing (`cordoned=` in the `runner.vm.placement` line).
`agent-runner status`
shows `cordoned=` per VM and the gauge `agent_runner_vm_cordoned` follows it.
`agent-runner vm uncordon <vm_id>` opens
it again; the state ends by itself when the VM is deleted or replaced.

## Retire

Activating a new golden marks the previous one `retired` at once.
The daemon removes every retired golden that no VM
references any more, 10 to 20 minutes after it became unused and never while an image build runs
(`vm.golden_removed` in the log; `doctor` warns `golden_disk unused` while some wait).
A golden that only long held stopped VMs keep is counted in the value of `doctor`'s `stopped_vms` (`goldens`, `golden_bytes`).
`agent-runner image retire
<version>` deletes one at once (refused while a VM references it, and `golden_current` for the ready one).

**Rollback:** there is no command to reactivate a retired golden.
Roll back by checking out the previous release
commit of the agent repository and running `agent-runner image build` again (a new golden of the old inputs becomes
`ready`); VMs move to it at their next start as above.
Test a release on one runner device before the others.

## Test-mode goldens and shared caches (development only)

E2E and attack-suite runs build TEST_MODE goldens (`image build --test-model-port <port>`, ADR-036) or clone the shared
cache `cache-golden-<sha12>` with `image adopt` (TEST_MODE only, ADR-027 §7).
Never build or adopt a TEST_MODE golden
on a production runner; doctor warns `test_mode_on` when `AGENT_RUNNER_TEST_MODE` is not `0`.
