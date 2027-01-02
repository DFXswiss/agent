# ADR-5898: A VM leaves nothing on its device, and everything of an agent session lies centrally, stored once

Status: Accepted (2027-01-02), on the owner's decision of that day (rule [E-112](../KONZEPT.md#e-112)).
This record decides the target and the order of the steps that reach it; it builds nothing, and each step after the first is a later pull request.
Step 2 is built by #5940 ([as built](#step-2-as-built-2027-01-02-pull-request-5940)).
It amends [ADR-059](059-work-vm-on-request.md) (addendum 4: an idle work VM is stopped and keeps its disk on its device).
It amends section 1 of [ADR-111](111-bounded-hub-storage.md) and the addendum of 2026-12-12 of [ADR-072](072-session-context-resume.md) (a checkpoint holds no workspace, and what git does not hold is lost with the VM).
It amends section 3 of [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (the agent itself saves its work by committing and pushing) and answers its first open point.
Each of the four carries its amendment of 2027-01-02, and each keeps describing the built state until the step that changes it is merged.
The specification carries a note of the target at sections 3.7 and 6.6 of `spec/05-runner.md` and at section 7 of `spec/13-work-vm.md`.

- [KONZEPT](../KONZEPT.md): [E-112](../KONZEPT.md#e-112), [E-08](../KONZEPT.md#e-08), [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-93](../KONZEPT.md#e-93), [E-100](../KONZEPT.md#e-100), [E-109](../KONZEPT.md#e-109)
- Deviates from DESIGN.md: no
- Summary: A test VM and a work VM are deleted completely when their work has ended; a work VM its session expressly ordered kept is stored centrally and can be opened again on any device; context, history and local files of every agent session are synchronized to the central store at all times, each piece once, with git data in the Git mirror.
  The record names ten ordered steps, none behind a feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

A runner device is meant to be an exchangeable host of VMs that holds nothing of its own ([E-78](../KONZEPT.md#e-78)).
In the built state the work of a session still lies on the disk of the VM it ran in, and that VM lies on one device.

Measured on 2027-01-02 on a production device:

- Two stopped VMs of one workgroup held 36 GiB of disk.
  They were two and three image generations old, and 33 suspended sessions were bound to them.
- The device could not take them to the current image, because that makes the new VM before it deletes the old one, and there was no disk for a second VM.
  The runner retried and failed for lack of disk 110 times for one VM, and nothing was freed.
- The proof of a work VM start, a step of the device's release, failed three times for lack of disk until an operator deleted the two stopped instances by hand.
- With that deletion the 33 sessions lost every file that was not pushed, because the hub stores the conversation of a session and no local files ([E-67](../KONZEPT.md#e-67), sharpening of 2026-12-12).
- A session's workspace with one checked-out repository took about 0.5 GiB; fifteen sessions in one VM took 4.8 GiB, beside 3.5 GiB of the system.
- An idle work VM is stopped and keeps its disk on its device ([ADR-059](059-work-vm-on-request.md) addendum 4).

So a device filled up with VMs that did no work, a full device blocked its own clean-up, and the one way out cost the sessions their unsaved work.
[E-109](../KONZEPT.md#e-109) already ends an agent with its job and leaves the device as it was.
It left the work itself to the agent, which has to commit and push before its end, and it did not decide what becomes of the VMs an agent asked for.

## The rule

1. When a test run has ended, everything of its VM is deleted completely.
2. When a work VM has done its work, everything of it is deleted completely, unless its session expressly ordered it kept.
3. A kept work VM is stored centrally at the hub once it works no more; the runner device is clean afterwards, and the VM can be opened again on any device.
4. The context, the conversation history and the local files of an agent session are synchronized to the central store, fully automatically and always.
5. Git data is kept as git data in the central Git mirror.
6. Nothing is stored twice.

## Decision

The sections below fix how the rule is read, so that every later pull request and every review has one reading to measure against.

### 1. Three kinds of things, three rules

| Kind | What it is | What stays after its work |
| --- | --- | --- |
| Test VM | the VM of a test run of `test.run` | nothing; results, logs and exit codes lie centrally |
| Work VM | the separate Ubuntu VM a session asks for, the browser VM included | nothing, or on an express order the VM itself, centrally |
| Agent session | a main session or a subagent of any agent program | everything: context, history and local files, centrally |

The VM an agent session runs in is none of the first two.
It holds nothing that is not also in the central store, so it can go whenever no live agent needs it ([E-109](../KONZEPT.md#e-109)).

### 2. When the work has ended

- **A test VM** has done its work when its run has ended, with any result.
- **A work VM** has done its work when the agent it belongs to has ended or has released it.
  An idle time alone ends no work VM and keeps none: the idle stop with a kept disk falls away.
- The hub decides every end, and the device carries it out ([E-76](../KONZEPT.md#e-76)).

### 3. The express order

- A session orders a work VM kept with an operation of the platform, for that one VM.
- Nothing else keeps a work VM: no default, no setting, no size, no age and no guess from its content.
- The order can be given at any time before the VM has done its work, and it can be taken back.

### 4. What "stored centrally" means for a work VM

- The state needed to open the VM again is its disk.
- The disk is stored as what differs from the image the VM started from; the image is stored once and not with each VM.
- The device deletes its copy only after the central store confirmed that it holds the VM completely.
  A transfer that fails is reported, the VM stays where it is, and nothing is lost silently.
- A kept work VM belongs to no device.
  The hub decides on which device it is opened, as it places any start ([E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92)).
- A kept work VM holds no credential of the platform, as a work VM never does ([E-08](../KONZEPT.md#e-08)).

### 5. What is synchronized of an agent session

- **Context:** what the agent program needs to continue the conversation.
- **History:** the conversation with its tool calls and results.
- **Local files:** the files the session created or changed in its workspace and its home directory.
- The synchronization runs during the work, without any act of the session, for every agent and every agent program alike ([E-100](../KONZEPT.md#e-100)).
- A session that is restored gets all three back, on any device.

### 6. Nothing twice

- A file whose content git already holds is not transferred: the central store keeps its reference (repository, commit, path).
- Commits and other git objects a session made are git data and go to the Git mirror.
- A file that is no git data is stored once in the central store, and an unchanged file is not transferred again.
- The base image of a kept work VM is stored once.
- This keeps the aim of [E-67](../KONZEPT.md#e-67): the hub database holds no copy of code.
  What changes is that the work of a session that git does not hold yet is no longer lost with its VM.

### 7. What rule E-66 means here

- What a VM holds on a device is not data the hub received.
  Deleting a test VM, a work VM that was not ordered kept, and the device's copy of what the central store holds completely is therefore no deletion in the sense of [E-66](../KONZEPT.md#e-66).
- What the central store holds is received data.
  The software does not delete it of its own accord; a person may delete it.

### 8. No feature switch

Neither the rule nor any step has a feature switch.
A step that cannot be reached at once is built and rolled out in the order below.

## The steps

Each step is one pull request or a small group of them, and each names what is measurable after it.

1. **The rule texts.**
   This pull request: the entry E-112, this record and the amendments.
   Measurable: the documents state one rule.
2. **A test VM leaves nothing.**
   An inventory of what a test run leaves on a device today, and a check that fails when anything of an ended run is found.
   Measurable: zero remains of ended test runs per device.
3. **A work VM is deleted with its work.**
   The end or release of its agent deletes the VM; the idle stop with a kept disk is removed.
   Measurable: no stopped work VM on any device.
4. **The central store for local files and kept VMs.**
   The place, its bounds and its sealing are decided and built, outside the hub database.
   Measurable: the store takes, returns and accounts an object of each kind.
5. **The order to keep a work VM, and its transfer.**
   The operation, the transfer of the difference to its image, the confirmation and the deletion on the device.
   Measurable: a kept VM lies centrally, and its device holds nothing of it.
6. **Opening a kept work VM on any device.**
   Measurable: a VM kept on one device opens on another with the same files.
7. **Git data of a session in the Git mirror.**
   Decided first how the mirror takes data that is not on GitHub.
   Measurable: a commit a session made is readable from the mirror before it is pushed.
8. **The local files of a session are synchronized.**
   During the work, with references for what git holds.
   Measurable: per session the time of the last completed synchronization and the bytes not yet transferred.
9. **A restored session gets its local files.**
   A successor started from the central store, on any device, finds the workspace of its predecessor.
   Measurable: a session restored on another device has the same files, compared by content.
10. **The loss paths are removed.**
    The notes that name files lost with a VM and the wait of an end on unsaved files go, because nothing is unsaved any more.
    Measurable: no end reports unsaved files.

Steps 2 and 3 need nothing of the later steps.
Steps 5 and 6 need step 4, step 8 needs steps 4 and 7, and steps 9 and 10 need step 8.

The rules documents `CONTRIBUTING.md` and `REVIEW.md` state [E-67](../KONZEPT.md#e-67) as it is built today: work that git does not hold is pushed by the session and not stored by the platform.
They keep binding every change until a rules pull request of its own changes them, and that pull request is merged before step 4 and step 8 are built.

## Step 2 as built (2027-01-02, pull request #5940)

The inventory is the section "What a test run puts on a device" of [runner-host-inventory.md](../runner-host-inventory.md#what-a-test-run-puts-on-a-device); the behavior is section 12.2f of [spec/13-work-vm.md](../spec/13-work-vm.md).

- **One net below the paths.**
  Each path of a run keeps removing its own things.
  Each round of the daemon task `workvm` then lists what lies on the device for a test run, leaves out what a live run or a wanted result holds, removes the rest and looks again.
  Reason: a repair of each single failing step would still miss the next one, and a remainder must not wait for a restart.
- **Who holds a thing is registered, not guessed.**
  A run names its VM and its scratch directory while it uses them, and no age decides.
  Reason: a wrong guess would delete the VM of a live run, and a time limit would be a number the device decides ([E-76](../KONZEPT.md#e-76)).
- **Result files stay until `kept_until`.**
  The archive a run was asked to keep ([ADR-2488](2488-a-test-run-hands-over-result-files.md)) stays on the device of its session for the time the hub names, today a day, and is not counted before.
  Reason: later runs of the task and `workvm_sync` read it there, and the central store that could hold it comes with step 4; [E-67](../KONZEPT.md#e-67) keeps it out of the hub database.
  This is the one part of the rule's first point that is still open, and KONZEPT part D names it.
- **A sealed result of a placed attempt is on its way.**
  It is not counted before the time the hub named for it.
- **The end is kept before the VM goes, and the hub hears of it right after.**
  The deletion of the VM does not wait for the hub's answer: the end is sealed on the device first and is then delivered, also over a restart.
  Reason: the hard lifetime of a run's VM ([ADR-1849](1849-a-test-or-ci-vm-lives-at-most-90-minutes.md)) must not depend on the connection to the hub.
  The complete output of a run is stored nowhere, as before (section 12.3 of the same spec).
- **A reading that is not known is not zero.**
  Before the runs of the former process are judged, without the volume of the slot homes and after a failed look the device reports nothing.
- **The rows of ended runs go; the row of a deleted VM stays.**
  The latter is bookkeeping of identity, size and times and holds nothing of the run's content.
- **The reading:** `run_remains` with `count` and `bytes` per device in the device list of the Agent API, and the alert `agent-runner-run-remains` above zero.

## Not decided

- How the Git mirror takes git data that is not on GitHub.
  Today it only reads from GitHub ([ADR-4717](4717-a-git-mirror-in-the-local-network-serves-reads.md), [E-93](../KONZEPT.md#e-93) point 12), and whether it is switched on is not decided.
- Where the central store lies and which bounds it has.
  Pull request #5855 records the rule that large data stays outside the database; this record follows whatever is decided there.
- How often the synchronization runs, and therefore how much a failing device can cost at most.
- Whether files a command can rebuild (installed dependencies, build output) are synchronized or only named as rebuildable.
- Whether a kept work VM keeps only its disk or also its running processes.
- How long a kept work VM stays in the central store, how large it may be, and who pays for it.
- What measures that a kept work VM works no more.
- How the central store is sealed; until decided otherwise it follows the rules of a checkpoint, sealed for the workgroup of the task.
- How the stored disk of a kept work VM is kept free of files git already holds, such as a checked-out repository, so that nothing is stored twice.
  It is decided before step 5 is built.
- What becomes of a credential a session itself put on the disk of a work VM, such as a released vault item or a login, when that VM is kept and stored.
  The platform puts none there (section 4), and this point is decided before step 5 is built.

## Consequences

- A device can be emptied or replaced without a loss once the last synchronization of its sessions is complete and the transfer of every kept work VM on it is confirmed.
  What a device that fails before that can cost is what changed since the last completed synchronization, and a kept work VM whose transfer is not confirmed yet.
- A full device no longer blocks its own clean-up: a test VM and a work VM that was not ordered kept go without anything being moved first.
  The VM of an agent session goes without a loss once the last synchronization of its sessions is complete.
  A kept work VM waits for its confirmed transfer (section 4).
- The end of an agent no longer depends on the agent having pushed.
- The central store grows with the work of the sessions and with every kept VM, and the software does not delete from it of its own accord.
  Its size has to be measured and shown from step 4 on.
- Every transfer costs time and network; the bounds of step 8 decide how much.
