# ADR-1299: No work for a device whose runner is below the minimum runner version

Status: Accepted (2026-12-15), the owner's rule of 2026-12-15 after a hub release ran ahead of the runners
Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) (2026-12-21): the minimum is at most the runner version of its release and rises for VM operation only (section 1).

- [KONZEPT](../KONZEPT.md): [E-89](../KONZEPT.md#e-89), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78)
- Deviates from DESIGN.md: no
- Summary: Every release has one runner version, a whole number the runner names on every connection of its live channel; the hub release expects a minimum that is never above the version of its own release (since ADR-1932 raised for VM operation only).
  A device whose running runner is below it, or names none, gets no new work from the hub: no session, follow-up, move, successor, subagent and no operation handed to it as a central executor.
  Running work is not stopped; work that has no other device waits visibly with `device_outdated` and is never placed on the old device.
  The device lists show `below_minimum_version` with the running and the expected version.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-15 a hub release ran ahead of the runners: the runner of one device switched to the new release at 10:52, sessions on the goldens of the older guest and a Mac mini of the class sold still ran an older release, and every comment and every work VM of the sessions on the older devices broke.
The hub kept giving work to devices whose runner did not carry out what the new hub sent.
Until now the hub knew only the capabilities a runner announces (`Agent-Features`, ADR-060 decision 6) and decided per feature; the `agent_version` of the device list is the version of the enrolment and never changes.
The owner's rule, in the owner's words: „wenn eine Maschine nicht die erwartete Mindestversion lokal am Laufen hat, dann darf der Hub dieser Maschine keine Aufträge geben.“

## Decision

### 1. One runner version per release, one source

`agent_runner.sync.ws.RUNNER_VERSION` is the runner version of the release, a whole number.
`agent_hub.device.runner_version.MINIMUM` is the version the hub of the release expects; a test keeps it at most `RUNNER_VERSION`, so a hub never expects a runner its own release does not ship.
A release raises `RUNNER_VERSION` when its runner carries out something an older runner does not; since ADR-1932 the minimum follows only for VM operation, never for a business rule.
It is no setting, neither of a device nor of an environment, and no feature switch: a bug fix never sits behind a switch.
Versions compare as numbers.

### 2. The runner reports, the hub decides

The runner names its version in the header `Agent-Runner-Version` of the signed upgrade request of `GET /v1/device/ws`, next to `Agent-Features`; an older hub ignores the header.
The hub stores it on every connection in `hub.device.runner_version` (migration `20261215141500_device_runner_version`), so the column always holds the runner that runs now.
A runner that names none, or a value out of form, is a runner from before this rule: unknown, which is below every minimum.
The runner decides nothing with the number (rule E-76); the hub judges it.

### 3. What the hub does not give a device below the minimum

- The scheduler's candidates carry `Candidate.below_minimum` (`agent_hub.scheduler.load.candidates`), and such a device is not eligible (point 1a of `agent_hub.scheduler.core`, right after online).
  Every path that takes its candidates there respects it: a new session, a follow-up, the successor after a device failure, the moves of ADR-631, a subagent placed elsewhere and the rescheduling of waiting sessions.
- A chosen device below the minimum is left like any device that is not eligible (rule E-78 point 6).
- A subagent of a parent whose device is below the minimum starts on another device that has room and announced `capacity.move`, never on the parent's device (`agent_hub.operations.placement.below_minimum`), also not for a child bound to its parent.
  The child goes elsewhere only when the parent's runner announced `capacity.move` too (ADR-1284 decision 6: an older runner refuses `child_elsewhere`); otherwise the `subagent.request` is denied with the existing code `workvm_unavailable`, which an older runner reads.
- A central executor below the minimum is handed no operation (`agent_hub.central.store.route_operation`); the session's own device executes it as before.
  The shared checks of the central executors leave it out as well (`central.store.serving` and `online`, through `current`), so it takes no device request, serves no relay and holds no secrets function; it is not the DFX key issuer (`models.dfx.issuer`).
  The device reader of the repository overview (`repos.store.reader_of`), which left it out as well, is removed (ADR-1137 section 9, pull request #1317).
- A prompt and an instruction of `subagent.instruct` are work as well.
  For them a device below the minimum counts exactly like an offline device, and its work continues the way a device failure continues it (ADR-087), never with the moves of ADR-631, which an older runner does not speak (`agent_hub.failover.outdated`):
  - Its device state lists no pending prompt of a session that has started and no open instruction of a child placed apart from its parent (`runner_version.withheld`); a follow-up prompt to such a main session sends no hint and tells its author that it waits for a device.
    A start the hub handed before keeps its first instruction.
  - The failover sweep (every 15 s) takes each task with a session there that rests (`idle`, `suspended`) and holds a pending prompt or an open instruction, while none of its sessions there does something.
    It takes such a task only once the device has been below the minimum for two hours (`outdated.GRACE`, amendment of 2026-12-21 below).
    Its main session there: the task's sessions on that device end `stopped` with `runner_not_updated` and their operations end, and the successor takes the pending prompts from the newest checkpoint (`agent_hub.sessions.failover.successor`), placed on a device that meets the minimum.
  - Without such a device the successor waits with the scheduler's reason, `device_outdated` when every online device is below the minimum, and the rescheduling places it once a device meets it.
  - A child there whose main session runs elsewhere ends like a child on a failed device; the main session may ask for a new subagent.
  - A running turn is never ended: the task is taken once its sessions there rest.
  - The work of a monitor (ADR-940) counts as well: the hub orders no new run for such a device (`monitor.store._order_due`), and its device state lists no wake and no notice to the owner's hosted orchestrator.
    A run ordered for the device before it fell below the minimum was handed and stays listed until it is reported or lost, like a start handed before.
    A resting monitor session with an undelivered wake or a due run, and a resting hosted orchestrator session whose owner has an undelivered notice or an open orchestrator message ([ADR-1495](1495-monitor-self-heal-deadman.md)), continue elsewhere like one with a pending prompt (`failover.outdated.monitor_work`), and the successor gets the wake, the notices or the run there.
  - The sweep judges only a connection whose version the live channel of this release judged (`device_presence.runner_reported`): a presence row from before the migration ends nothing until the device connects again, while the scheduler already counts its unknown version as below, so work only waits for that short time.
- A device below the minimum serves no purpose of a device request (`can` of `GET /v1/me/devices` is empty, so no client prefers it for a login), and the hub refuses a new request to it with `409 peer_outdated` and the device (`agent_hub.requests.store.create_request`); a step of a chain that runs there already (`follows`) goes on.

### 4. What stays

Work that runs on such a device is not stopped: its sessions, their work VMs and their own operations go on until the runner of the release connects.
A task whose only online devices are below the minimum waits `device_outdated` (no new reason: the category `waiting_for_device` and its texts exist), and the placement log names each such device `below_minimum_version`.
A waiting session is placed by the next rescheduling once a device meets the minimum.

### 5. Visible

`GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` serve `runner_version` per device (`contracts/common.json#/$defs/device_runner_version`): the state `ok` or `below_minimum_version`, the running version (null: none named) and the expected one.
`agent-platform device list` prints it with the hub's row.

### 6. Release order: the runners before the hub

A release that raises the minimum runner version releases its runners first and its hub after them (since ADR-1932 a release that raises only `RUNNER_VERSION` keeps the usual order, because its hub accepts the older runners), an exception to "update the hub before the runners" ([hub-operation.md §1](../runbooks/hub-operation.md#1-operating-rules)).
An older hub ignores the header `Agent-Runner-Version`, so the new runners run under it as before; when the hub of the release starts, every device whose runner switched meets the minimum at once, and only a device that really did not get the runner is held back.
The release command lives with the hub stack in the operator's infrastructure repository, not in this repository, and its phases put the hub before the runners ([platform-release.md §1](../runbooks/platform-release.md#1-what-one-release-does)); the order an operator follows is in [platform-release.md §1.2](../runbooks/platform-release.md#12-a-release-that-raises-the-runner-version).
The rule holds for every device ("eine Maschine"), also a device an organization owns: the runner package of the release for own devices is published before the hub as well ([own-device-release.md](../runbooks/own-device-release.md)), and such a device installs it by itself or its owner installs it at once.

## Consequences

- With this change the number starts at 1: every runner before it names none and gets no new work until it runs this release.
- Released in the order of section 6, no device is held back except one whose runner did not switch (on 2026-12-15 the Mac mini M6 that still ran an older release, as intended).
- Released in the usual order (hub first), every device takes no new work from the hub's switch until its runner switched, and work waits visibly meanwhile; in DEV and STG the hub's timer switches the hub at the merge by itself, so there the runner phase must follow at once.
- A device an organization owns is judged like a platform device: until its runner runs the release (its own update from the published package, or its owner's installation) it gets no new work, and a resting session with new work continues on another device of the workgroup or waits `device_outdated`.
  The web device list (badge) and `agent-platform device list` show `below_minimum_version` with the running and the expected version, so its owner sees that it must be updated.
  An organization whose only device is below the minimum waits until its owner updates it.
- Work already handed to an older device before it fell below the minimum (a start in its queue) is not withdrawn by this rule; the moves of ADR-631 still take a task off a short device.
  Moving such queued work away is a follow-up on the moves as #1284 rebuilt them.

## Alternatives

- The commit of the release as the version: commits do not order, and a release that does not change the runner does not switch it (`release.plan runner=keep`), so the hub would refuse devices that run a fitting runner.
- A feature token in `Agent-Features`: the tests and tools set the feature list of a device for many other reasons, and a token cut off by the bound of the list would read as an old runner.

## Amendment of 2026-12-21: a release does not end resting sessions

On 2026-12-21 the hub was released with a minimum its runners did not have yet, for more than an hour.
In that time the failover sweep ended eight resting sessions on four online devices `stopped` with `device_failed`, each within seconds of a new prompt, and rebuilt them elsewhere: twenty minutes lost and a context restored for nothing.
The device had not failed: it was online and only waited for its runner's update.

- A resting session on a device below the minimum now stays there for `agent_hub.failover.outdated.GRACE` (two hours).
  The grace counts from the first connection the hub judged below (`device.runner_below_since`, migration `20261221172355_device_runner_below_since`), so a reconnect with the same old runner does not restart it.
  Its new instructions stay withheld, and the runner takes them in place once it reports the minimum: nothing is stopped and nothing replaced.
- Monitor work does not wait for the grace (Review 2 at 31769a0): a monitor's wake or due run and a notice or open message to the owner's hosted orchestrator (`outdated.monitor_work`) reach no such device, and two hours without them would raise the monitor's dead-man alert in every release.
  A resting session with monitor work moves at once, as before this amendment, with `runner_not_updated`.
- Only after the grace does the sweep move it, as section 3 says, with the reason `runner_not_updated` instead of `device_failed`, for the ended sessions and the first transition of the successor.
  `device_failed` stays for a device that is gone (`agent_hub.failover.sweep`).
- The successor's row says `runner_not_updated: true`, and the device state lists a failover for it only when it repeats the last instruction of a session that rested for open work ([ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md)).
  Otherwise the session it continues accepted nothing to hand over (contracts/changes/RUNNER-NOT-UPDATED.md).
- The successor pins the task's newest complete checkpoint like every successor, so the move waits until the checkpoint of the session's last turn is complete, at most `agent_hub.failover.outdated.CHECKPOINT_WAIT` (10 minutes) after the session began to rest (Review 2 at c8baaac).
- The operations of the ended sessions still end with the operation error code `device_failed`, whose texts already name a runner below the minimum.
- `AGENT_HUB_DEVICE_FAILOVER_SECONDS` stays as it is: it bounds the wait for an offline device, while the grace bounds the wait for an online device whose runner is not updated yet.

## Amendment of 2026-12-22: one file per raise

Nine open pull requests each raised `RUNNER_VERSION` to the next number in `runner_version.RAISES` and `ws.py`, so every merge threw the others into conflict.

- The released raises 2 to 11 stay frozen in `agent_hub.device.runner_version.RAISES` with their numbers, decision records, kinds and reasons; `FROZEN_VERSION` (11) is the highest of them, on both sides (`agent_runner.sync.ws.FROZEN_VERSION`).
- Every later raise is one file of its own in `runner_raises/` of `agent_hub` and, byte for byte, of `agent_runner`: the hub imports nothing of the runner (`tests/platform/test_import_boundaries.py::test_hub_imports_neither_runner_nor_guest`), so each package reads its own copy, as with `vm_packages.json`.
- The file is named by its decision record or pull request (`ADR-<n>.json`, or `PR-<n>.json` when that decision record already names a raise, as a file now or before or in `RAISES`) and holds exactly its kind (`vm` or `rule`) and its reason, no number.
- The runner version of a release is `FROZEN_VERSION` plus the number of raise files, counted once at import on both sides (`ws.RUNNER_VERSION`, `runner_version.RELEASE_VERSION`), so no request reads a file.
- Version N is the first N raises in merge order; a raise is only ever added, so a released number never changes its meaning, and two pull requests that each add a file merge without a conflict and count the same in either order.
- A raise file is never removed or renamed, also not by a revert.
- A raise name is never reused: a new raise file takes neither a name develop ever added nor a decision record or name of `RAISES`.
  The one exception is a restore: a file that brings back the bytes develop last added under its name, which no frozen raise holds, repairs a slip.
- The guard `scripts/runner_raises.py` checks this on every head of the light check: `scripts/light_consistency.py platform` runs it before its tests, after it fetched develop's history without file contents into the shallow checkout.
  It checks the state of the tree against the merge order: every raise file develop's first-parent history added up to the merge base (`git log --first-parent --diff-filter=A`, a name added again at its last addition), then the tree's new raise files.
  The tree must hold the oldest of them frozen in `RAISES` as 12, 13, ... with their kind and reason and every later one as a raise file with the bytes it was added with, must not reuse a name, and must not fall below the base's runner version.
  A slip that reached develop fails every change until one repairs the state.
  It reads only the base's `runner_version.py` and the added bytes of the raises a tree freezes, in one batched fetch, and compares every other raise file by its blob id.
- `MINIMUM` stays a frozen number that points into `RAISES`, with every rule of ADR-1932.
- A raise of the kind `vm` that the minimum must follow is merged as a file by an earlier pull request first; a later pull request freezes it and raises `MINIMUM`.
  It moves that file and every raise file merged before it into `RAISES` under their numbers in merge order, taken from the history of develop, with the file's name as the decision record.
  In the same change it deletes those files and moves `FROZEN_VERSION` on, so the runner version stays the same.
- Number constants of the hub that name a runner version (`agent_hub.automerge.rules.policy.REVIEW2_MODELS_RUNNER`) point into the frozen raises (`tests/platform/test_runner_raises.py`).
- After this change alone the runner still reports 11, so hubs and runners of different releases keep working in any order.
