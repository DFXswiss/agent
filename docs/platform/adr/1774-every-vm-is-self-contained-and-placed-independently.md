# ADR-1774: Every VM is self-contained, and its placement is independent of every other VM

Status: Accepted (2026-12-19, owner decision); sets the target of rule [E-92](../KONZEPT.md#e-92) and turns every place where a VM depends on sharing a device with another VM into an implementation gap (section 5).
It changes no code, no runtime behaviour, no permission, no secret and no security control by itself; the implementation follows in separate pull requests.
Sharpened by [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (2026-12-22, rule [E-96](../KONZEPT.md#e-96)): the guest of each VM speaks to the hub itself and the launcher on macOS carries no data (D-2020-7), which closes the host path between the runner and a guest.
ADR-2020 D-2020-13 decides the workspace transfer that section 3 leaves open (the session's calls and changed files through a relay of the hub that stores nothing, end to end encrypted), and the packages ML-17 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) close the gaps V1 to V6, first after ML-01 (D-2020-14).
The owner sharpened [E-78](../KONZEPT.md#e-78) point 6 on 2026-12-22 ("es muss vollständig egal sein auf welchem gerät die vm läuft"): the texts section 5 and the consequences call built state are open deviations of E-78, never rules.

- [KONZEPT](../KONZEPT.md): [E-92](../KONZEPT.md#e-92), [E-78](../KONZEPT.md#e-78), [E-76](../KONZEPT.md#e-76), [E-71](../KONZEPT.md#e-71), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87), [E-90](../KONZEPT.md#e-90)
- Deviates from DESIGN.md: no
- Summary: Every VM of the platform is self-contained; whether two VMs run on one device or on two devices makes no difference to their interfaces, data, authorization, isolation, lifecycle or results.
  The hub places each VM on its own, on the least loaded eligible device, and gives it to another eligible device when the chosen one cannot admit it, without moving any other VM or session.
  No VM uses a same-host shortcut: no shared host path, no implicit access, no runner-local state, no location and no local credential of its host.
  The built state still binds the VMs of a session to the session's device; those bindings are the gaps of section 5, not exceptions.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-19

The owner's words, verbatim: „eine vm hat immer in sich selbst geschlossen zu sein, es darf keinen unterschied machen ob zwei vm auf demselben gerät laufen oder auf zwei getrennten geräten, es darf keine elemente geben die dabei einen unterschied machen würde“.
On the order of the work: „erst die regeln als pr, danach die umsetzung“ - this ADR is the rules; the implementation is a separate change.
[E-92](../KONZEPT.md#e-92) records the decision.

## Context

- [E-78](../KONZEPT.md#e-78) point 6 already says that no work hangs on a device and that sessions, work VMs, tests, CI checks and image builds run on any device.
  It speaks of devices; it does not say that a VM is independent of the other VMs of its task.
- [ADR-059](059-work-vm-on-request.md) decision 11 put a work VM on the device of its session because the workspace mirror is local; [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) lists "the work VMs, browser VMs, test runs and CI VMs of a session" as "a required affinity".
- The [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) addendum of 2026-12-12 withdrew the handover of a `test.run` and of a CI check through a workspace copy at the hub (owner decision "agent hub soll keine code kopieren speichern, das macht git"), and left the owner a question: restore the move by a relay that stores nothing, or accept that a test run is bound to its session's device.
- The work start admission of [13-work-vm.md](../spec/13-work-vm.md) §2 (WORK-START) can only place a start elsewhere by moving the whole session through the release protocol of ADR-631; when it cannot, the start stays on the caller's device.
- Observed on 2026-12-19 (pull request #4234 of a DFX repository): the session's device had a VM disk quota of 100 GiB taken by two VMs of 50 GiB, and the fresh test VMs of 1 and 2 cores the task asked for did not fit there; two of their starts ended in timeouts before they started.
  What the records establish is that local disk shortage, those two timeouts before the start and that the built state has no independent placement of a test VM: its only way to another device is to move the main session.
  Other runners ran other DFX tests at the time; the records do not establish that a particular other device was eligible for this task or had room for these VMs at that moment.
  Section 6 therefore makes an eligible second device with room a controlled scenario of the acceptance, not a claim about that day.

## Decision

### 1. The rule

1. **Self-contained.**
   A VM holds or receives through declared, device-independent interfaces everything it needs: its image, its inputs, its workspace, its credentials as the existing rules release them, and its result path.
   It needs nothing that exists only because another VM, its session or its parent runs on the same device.
2. **No difference between one device and two.**
   For any two VMs - a session and its work VM, a session and its test VM, a parent and its subagent, a session and its browser VM, a CI job and its controller, a build and its consumer - it makes no difference whether they run on one device or on two.
   Interfaces, data, authorization, isolation, lifecycle and results are identical in both cases.
   An element that would make a difference is a defect, whatever its reason.
3. **Independent placement by the hub.**
   The hub places every VM on its own ([E-76](../KONZEPT.md#e-76)): on the least loaded eligible device by the order of [E-71](../KONZEPT.md#e-71) and ADR-1452.
   Eligibility is the device's health, version, size class, capacity and the organization's boundaries; never the location of another VM.
   Running on the same device as a related VM may be the result of that order; it is never a condition and never a shortcut.
4. **Automatic reassignment.**
   When the chosen device cannot admit the VM (RAM, disk, cores, health, a refused or failed start), the hub gives it to another eligible device that can, without a person's action.
   Only the VM in question goes elsewhere: no other VM is stopped, moved or restarted for it, and the session that asked does not move ([section 3](#3-not-a-solution)).
   When no eligible device can admit it, it waits visibly with its reason and starts as soon as one can.
5. **No same-host shortcut.**
   No VM depends on shared host paths or mounts, implicit access to its host or to a sibling VM, runner-local state of another piece of work, the location of another VM, or a credential that happens to lie on its host.
6. **Same workspace, exactly once.**
   A VM that works on a session's workspace (`workvm_exec`, `test.run`) sees exactly the session's workspace, uncommitted changes included, on another device as on the same one.
   Nothing runs twice and nothing is lost: a reassignment does not repeat a command that ran and does not drop a change.
7. **No implicit user action.**
   No placement or reassignment needs a step of a person, a push, a commit or any other effect the instruction did not ask for.

### 2. Scope

Every VM and every interaction between VMs of the platform: the session's VM, the development work VM of `workvm_exec` ([E-90](../KONZEPT.md#e-90)), the test VMs of `test.run`, the browser VM of the platform browser, subagents and their sessions, the CI VMs of the platform checks and the VMs of image builds.
It covers the hub's placement, the device's admission, the workspace transfer, the delivery of inputs and results, credentials, logs and lifecycle (start, idle, release, end of the session, device failure).
A dedicated Mac (ADR-325, ADR-1106) is a whole device booked for a workgroup, not a VM placed by load; the rule applies to the VMs that talk to it.

### 3. Not a solution

- Moving the session (or the task) to make room for one of its VMs is no fulfilment of this rule: a VM is placed by itself.
  The release protocol of ADR-631 and the balancing of ADR-1452 section 6 stay for their own purpose (a device short of room, an uneven fleet); they are not the way to place a VM.
- A smaller disk image or a smaller default size is no solution: the rule is about placement and independence, not about making a VM fit the device of a sibling.
  Sizes stay as [E-84](../KONZEPT.md#e-84) and ADR-1085 define them.
- Binding a VM to its session's device and calling the binding a feature is no solution; the existing bindings are gaps (section 5).
- This ADR chooses no technology for the transfer of a workspace, inputs or results; each implementation change chooses one that keeps section 4.

### 4. What stays

- **No code at the hub.**
  The hub stores no copy of code or of repository or workspace files in any form, also not encrypted, also not temporarily ([E-67](../KONZEPT.md#e-67), ADR-631 addendum of 2026-12-12).
  A transfer between devices may pass through the hub only without being stored there; its mechanism is decided by the implementation.
- **Credentials stay where their rules keep them.**
  No credential is copied to the hub, to another device or into a VM to make a placement possible; no credential appears in a log or an output.
  Two separate regimes stay as they are, and neither stands in for the other:
  - Generic platform operations: the credentials a task's operations use reach a job only as the platform's existing rules release them ([ADR-101](101-agent-vault.md), ADR-904: per task and job; an SSH key never enters a VM).
  - DFX's own credentials: DFX's sole process is the per-device one - age files for the attested YubiKey of one device, served by that device's secrets socket, plaintext only in memory ([ADR-538](538-a-runner-is-only-hardware.md) §4c point 11); DFX needs no vault, and this rule asks for none.
  Work whose only credential source is one device is a gap of section 5, never a reason to bind other work to that device.
- **The frontend reads only the Agent API**, also for every view of placement, transfer and reassignment.
- **Every hub request and every database statement stays within 100 ms** ([E-87](../KONZEPT.md#e-87), [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)), each one individually, and the stricter limits that exist stay.
  A transfer of a workspace or of results is no long hub request: it runs outside the request path, and its state is read through the Agent API.
- The device decides nothing ([E-76](../KONZEPT.md#e-76)); the hub's coordination stays on the hub ([E-88](../KONZEPT.md#e-88)); a device below the minimum runner version gets no VM ([E-89](../KONZEPT.md#e-89)).
- A session's tests run in test VMs, the required checks of a public repository's pull request on GitHub Actions ([E-90](../KONZEPT.md#e-90), ADR-552).

### 5. Implementation gaps (built state at `develop` 0e570ae)

Each gap is a place where the built state contradicts section 1; it stays open until its own change closes it, and [KONZEPT part D](../KONZEPT.md#d-offen) lists them in the row of E-92.
None is implemented by this ADR.

- V1, the work VM of `workvm_exec` starts on the device of its session (ADR-059 decision 11, ADR-1452 "required affinity"): its workspace mirror is fed from the session's device.
- V2, a `test.run` runs on the device of its session (ADR-631 addendum of 2026-12-12, [03-api.md](../spec/03-api.md) "a `test.run` runs on the session's device"): it takes the workspace from there.
  This answers the open point of that addendum: the binding is not accepted; the move of a test run is restored without a copy at the hub.
- V3, the work start admission (13-work-vm.md §2, WORK-START) can place a start on another device only by releasing and moving the whole session (ADR-631); otherwise the start stays on the caller's device, also when it does not fit there.
  This is the missing independent placement that pull request #4234 met.
- V4, the browser VM of the platform browser starts on the device of its session.
- V5, a subagent stays on its parent's device while that device is as little occupied as the best other (ADR-1452), and a child bound to its parent (a test workgroup's shared VM) stays there; the preference is allowed only as the result of the order, the binding is a gap.
  Partly closed by pull request #1845, reverted by #2036 and brought back by ML-17 of ADR-2020 behind the hub switch `child_anywhere` (`src/agent_hub/features.json`; off, the placement is that of ADR-1452 above).
  While the switch is on, the first placement follows the one order of every candidate (`agent_hub.operations.placement.order`), the parent's device with no tie-break and no check of its own - except for a review subagent of its own program, for which the parent's device is no candidate (gap (d)) -, and the attempt after a refusal takes the same order.
  No full or ineligible device is named for want of one: without a usable eligible device that has room the child waits without a device with the scheduler's typed reason and the sweep places it once one has room (`placement.Waits`).
  Where it could never start - the parent's runner cannot follow a child elsewhere, or no other active device of the workgroup takes a remote child - the request is denied with `workvm_unavailable` instead; a waiting child whose request ended is ended by the sweep.
  A review subagent of its own program waits by the same rule for another device that runs that program (ADR-1882, amendment of 2026-12-26); where no other device could ever start it, it falls back as gap (d) says.
  (a) Closed by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md): a child placed after its registration - the attempt after a refusal or a stalled start, and a child that waited - goes to its parent's device like to any other once that runner announced `subagent.beside`.
  Such a runner starts the child from the request it already holds and follows it as a local one (`agent_runner.subagents.remote.BESIDE`).
  An older runner refuses a child it did not request in that moment (`subagent_not_requested`), so the hub leaves its device out until it is updated.
  Still open:
  (b) A child of a test workgroup's task VM (ADR-112) is a second process in that one shared VM, not an independent VM, and is not split, except a child of another program than its parent's, which goes to another device (ADR-1882); a child of a task holding a dedicated Mac (ADR-325) stays with the device that steers the Mac (an ownership constraint of ADR-325 and ADR-1106).
  (c) A parent whose runner has not announced `capacity.move` gets a child only on its own device while that device is eligible with room (protocol compatibility of ADR-1284 decision 6), else the request is denied.
  (d) A review subagent of its own program (ADR-1882 decision 4) never goes to its parent's device at its registration, also when the order would choose it, and is denied where only that device could take it: a deviation from section 1 points 2 and 3.
  One that waited, or the next attempt, is no longer concerned: it goes there by (a).
  Since the ADR-1882 amendment of 2026-12-23 such a reviewer is no longer denied: it falls back to the base's `review2_model` (reason `no_device`) and is placed as an ordinary child of the task, also on its parent's device; the deviation stays for a reviewer of the second program.
  Its reason ([ADR-1882, amendment "the reviewer never starts on its parent's device"](1882-review-2-prefers-the-accepted-second-program-model.md)): the parent's runner started a child it keeps from the registration answer, which named no program, so it would have started the task's program on the child's model.
  The registration answer names the child's program under the runner feature `child.program` ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6), and a subagent whose program the hub chose stays on its parent's device with it.
  What is left to close the gap is that the hub drops the exception for the reviewer.
  The owner decides the deviation.
  The acceptance of section 6 on physical devices has not run; it is the condition for switching `child_anywhere` on where it is off.
- V6, a platform check of `.agent/ci.json` runs in CI VMs of its controller's device, and a CI check with its head archive waits for that controller (ADR-1452, 13-work-vm.md §2; already a row of E-78 in part D).
- V7, a central image build has a hub placement, but the build's executor and its credentials come from one device's secrets socket (ADR-538 §4c point 11).
  Pull request #1847 closes only the refusal path of the build's VM (section 1 point 4): a device that refuses the VM before it exists reports `refused` with its placement, and the hub gives just that VM to another eligible device instead of ending the build `failed` (`contracts/changes/ADR-1774-central-build-refused-vm.md`).
  The gap of the executor and its credential source stays open; a second central executor needs a new decision of the owner (D-538-2).
  Closing V7 stays within DFX's per-device process (for example by enrolling a further device in it); it is no reason to move those credentials elsewhere.
- V8, a checkpoint above the hub's size limit stays on its device (ADR-111), and runner-local state is not fully synchronized (E-78 row of part D); work that needs either is bound to that device.
- V9, no test runs the same work once with two VMs on one device and once on two devices and compares the results (section 6).
- V10, `AGENTS.md` does not name the rule yet: it is a protected name that no platform session writes (ADR-045, ADR-1040), so a person adds its paragraph, as for ADR-1750 G7.

### 6. Acceptance

A change that closes a gap shows, on the platform, the same scenario twice: once with every VM of the scenario forced onto one device, and once with them forced onto two different devices.
It is repeatable: the same inputs give the same outputs, every run.
Both runs show the same:

- results: exit codes, outputs and files that come back, test results, review and CI states;
- workspace: the test VM and the work VM see the session's workspace with its uncommitted changes, byte for byte, file modes included;
- authorization and isolation: the same operations allowed and refused, the same credentials reached through the same releases, nothing reachable from one VM to another that is not reachable across devices;
- lifecycle: start, idle end, release, end with the session and after a device failure behave the same;
- records: the same operations, audit rows and logs, with no credential in any of them;
- exactly once: no command, test run or operation ran twice and no change was lost, also when the first device refused the start and the hub reassigned it.

The regression scenario of pull request #4234 is mandatory and controlled: the test sets up an eligible second device with room itself, and it does not rely on the fleet of that day.
It is accepted when: a device whose VM disk quota of 100 GiB is taken by two VMs of 50 GiB keeps them running; a fresh test VM of 1 core and one of 2 cores that cannot fit there start on another eligible device with room, automatically and without a person;
the main session stays on its device and is not released, moved or restarted; and the test results are the same as when the same test VMs run on the session's device.

Every hub request and statement of these runs holds the bound of ADR-1191, measured at the hub.

## Consequences

- A change that adds a dependency of a VM on sharing a device with another VM, a same-host shortcut or a placement condition on the location of another VM is a defect (`REVIEW.md`).
- A change that closes a gap of section 5 names it, keeps section 4 and shows section 6.
- Older texts that bind VMs of a session to its device (ADR-059 decision 11, ADR-631 addendum of 2026-12-12, ADR-1452's "required affinity", 13-work-vm.md §2) describe the built state until their gap closes; they are no exception and are kept as history.
