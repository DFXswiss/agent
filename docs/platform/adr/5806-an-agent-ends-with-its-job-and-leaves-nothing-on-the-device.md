# ADR-5806: An agent ends with its job and leaves nothing on the device

Status: Accepted (2027-01-02), on the owner's decision of that day (rule [E-109](../KONZEPT.md#e-109)).
This record decides the target and the order of the steps that reach it; the record itself builds nothing, and each step after the first is a later pull request.
The section [The steps](#the-steps) names at each step what of it is built.
It supersedes, for the target design, section 1 of [ADR-088](088-full-subagents-and-limits-as-settings.md) (a child lives until its main agent ends it).
It amends [ADR-072](072-session-context-resume.md) (sections 1, 4 and 6) and [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md) (addendum 1, point 7).
It amends the pauses of [ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) (section 3 and its bounds), [ADR-062](062-prepaid-credit-and-usage-billing.md) (section 6) and [ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) (section 4).
It also amends [ADR-093](093-workgroup-vms-follow-the-golden.md) (section 1), [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) (point 5) and [ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md) (the time of the wipe).
Each of them carries its amendment of 2027-01-02, and each keeps describing the built state until the step that changes it is merged.
Amended by [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)) for the target design: section 3, "The work in the workspace": the platform stores the local files of a session centrally, so the work no longer depends on the agent committing and pushing, and open point 1 falls away.
That passage, open point 1 and the consequence that work nobody committed and pushed is not carried by the platform describe the built state until steps 8 and 10 of ADR-5898 are merged.

- [KONZEPT](../KONZEPT.md): [E-109](../KONZEPT.md#e-109), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-81](../KONZEPT.md#e-81), [E-100](../KONZEPT.md#e-100), [E-106](../KONZEPT.md#e-106)
- Deviates from DESIGN.md: no
- Summary: An agent gets a job, does it and is ended by the hub; its conversation and its result lie in an archive at the hub, the runner device is left as it was before the agent started, nothing is paused, and a follow-up starts a new agent from the archive.
  The record names ten ordered steps, none behind a feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

Until now an agent outlived its job.
A subagent kept running after its turn, was suspended when idle and resumed by the next instruction ([ADR-088](088-full-subagents-and-limits-as-settings.md) section 1).
A main session rested on its VM between two prompts in the same way.
Most of these agents never got a second job, and what they left behind filled the devices.

Measured on 2027-01-01 and 2027-01-02:

- Of 856 failed sessions, 437 were subagents that had delivered their result and then sat idle until the 8-hour runtime limit of their unit ended them as failed.
  Of the 411 of them whose turns were counted, 333 had exactly one turn.
- Of 95 subagents of one task, 53 ended regularly.
  These 53 lived a median of 596 minutes after the end of their last turn, and 90 % of them up to 1,594 minutes.
  None of them was ended right after its job.
- Sessions failed when a VM that held resting sessions answered no more.
- Stopped VMs take disk space, and starts were refused for lack of disk while stopped VMs were kept.

So the platform counted finished work as failed, kept stopped VMs that nobody used, and lost live sessions to the remains of resting ones.
The one existing rule that ends an agent after its job covers review subagents only, and only where the hub leads the pull requests ([ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 5).

## The rule

1. An agent gets a job, does the job, and is then ended.
2. Its conversation history and everything else worth keeping is archived centrally at the hub.
3. After the end the runner device looks exactly as it did before the agent started.
4. Nothing is paused: no agent has a suspended state, and nothing of an agent is left on the runner device.
5. The rule holds for every agent, a subagent and a main session alike.
6. A follow-up starts a new agent from the archive at the hub.
   A follow-up is a further instruction, a wake-up, a review result or a merge.

## Decision

The sections below fix how the rule is read, so that every later pull request and every review has one reading to measure against.

### 1. When the job is done

- **A subagent** has done its job when the turn of its newest instruction ended and settled and its result reached the parent.
  Settled means that the last outputs of the turn arrived and that no operation and no child of it still goes on.
- **A main session** has done its job when its turn ended and its final archive is complete.
- An agent that waits for something the platform continues by itself (a model retry, credit, a quota, a login) has not done its job.
  Its wait becomes an end with an archive as well, and the hub orders the continuation (step 9).

### 2. The hub decides every end

A device decides nothing ([E-76](../KONZEPT.md#e-76)).
The hub decides that an agent ends, and the device carries the end out.
No idle time, runtime limit or clean-up of a device takes the place of that decision.
A limit that still ends an agent as failed stays a safety net behind the hub's order and is no part of the regular end.
While a person's terminal is attached to an agent, the hub holds the end, and the hold ends when the last terminal left.

### 3. Nothing is lost by the end

- **The result.**
  The result text of every instruction stays readable after the end, for the parent and on every surface that shows it.
- **The conversation.**
  The conversation history is archived at the hub before the device removes it.
  The archive is kept per conversation and follows the rules of a checkpoint: sealed for the workgroup of the task and without a workspace ([ADR-072](072-session-context-resume.md) section 3 and its addendum of 2026-12-12).
  An archive the hub did not take is the only copy: it holds the removal on the device, and the hold is reported and never ends by a silent deletion.
- **The work in the workspace.**
  The hub stores no copies of code ([E-67](../KONZEPT.md#e-67)), so the agent itself saves its work by committing and pushing.
  The end names every file that was not saved and never drops one silently.
  What happens then is an open point (below).
- **Running work.**
  An end the hub orders never ends a job that still runs.

### 4. The device looks as before

After the end of an agent and its final export, these are gone from the device: the agent's user, its directories, its unit, its token, its journal rows and its own VMs.
A session VM that a workgroup shares stays only while another live agent needs it, and it is deleted afterwards.
No VM is kept stopped for an agent that might come back, because no agent comes back: a successor is a new agent.
What remains on a device although it should be gone is reported per device, so that a remain is a visible defect and no silent state.

### 5. What rule E-66 means here

The software does not delete, of its own accord, data the hub received ([E-66](../KONZEPT.md#e-66)).
What an agent leaves on a device is not data the hub received.
Removing it once the archive is complete is therefore not a deletion in the sense of that rule, as the deletions on a device never were (`adr/README.md`).
The archive at the hub is received data, and the software does not delete it.

### 6. A follow-up starts a successor

A further instruction, a wake-up, a review result or a merge that concerns an ended agent starts a successor from the archive at the hub.
The successor continues the same conversation with its complete history, and nothing is summarised ([Idee 40](../KONZEPT.md#k-idee-40)).
The parent keeps the identifier it holds: an instruction to that identifier reaches the successor, and the parent learns nothing new in order to go on.
The hub starts the successor, on any suitable device, and no device keeps a place for it.
What waits for a successor is shown as a wait with its cause, never as work and never as ended ([E-106](../KONZEPT.md#e-106)).

### 7. Every agent program alike

The rule holds for every agent program in the same way ([E-81](../KONZEPT.md#e-81), [E-100](../KONZEPT.md#e-100)).
A program that cannot restore a conversation yet starts its successor fresh, with a reported note that says so, until it can.
That note is a defect to be closed and no second rule for that program.

### 8. No feature switch

No step below stands behind a feature switch.
Each step is active in an environment once its state is deployed there.

## The steps

This is the plan.
Step 1 is the pull request of this record, #5806; every further step follows in later pull requests, in this order.
A step that is built, or a part of one, says so with its pull request; a step without such a sentence is not built yet.
The first part of step 5 changes only how a conversation is restored and needs none of the steps before it, so it does not wait for them.
Each step names what can be measured once it is deployed.

1. **These rule texts.**
   Rule [E-109](../KONZEPT.md#e-109), this record and the amendments of the texts it changes.
   Measurable: every later pull request and review has one rule to be measured against; nothing changes in the running system.
2. **The hub ends every finished subagent.**
   This generalises the rule for review subagents of [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 5 to every subagent.
   The hub ends a child that has rested since the delivery bound and that has worked.
   It ends none with an open operation, a live child, an open or recent instruction, a due model retry or an attached terminal.
   Measurable: no finished child that nothing of this list holds rests longer than about 16 minutes or fails at the 8-hour limit of its unit.
3. **A subagent's result and jobs survive its end.**
   The final text is kept with the instruction.
   An end the hub orders never kills a running job.
   A child that was ended while its VM was stopped is stopped in the guest once the VM runs again.
   Measurable: the result of an ended child is readable at any later time, no job ends through an ordered end, and no agent of an ended child runs in a VM that was started again.
4. **The final archive of every subagent lies at the hub.**
   Measurable: every ended subagent has a complete final archive at the hub, or a reported reason why it has none.
   Built with pull request #5835 ([ADR-072](072-session-context-resume.md), amendment of 2027-01-02): the archive is written, kept per conversation under the subagent's own session ID and readable with its state in `GET /v1/tasks/{task}/contexts`; nothing restores from it before step 5.
5. **A follow-up starts a successor from the archive.**
   Each conversation has a stable work directory, so that the prefix of the model's prompt cache survives a restore.
   The first part is built with pull request #5841 ([ADR-072](072-session-context-resume.md), amendment of 2027-01-02, pull request #5841): a conversation restored from its archive keeps its work directory, for main sessions and subagents and every agent program.
   The successor of an ended subagent is not built yet.
   Measurable: an instruction to an ended child is answered by a successor that continues the same conversation, and the cached share of its first turn shows what a restore costs.
6. **Subagents end at the end of their turn.**
   Measurable: no subagent rests between two instructions, and the time from the end of a turn to the end of the child is the time the settling and the archive take.
7. **Children, operations and wake-ups no longer depend on a living parent.**
   Their end events go to the hub, and the hub starts the successor of the parent.
   Measurable: no child, operation or wake-up ends or is lost because its parent ended, and each of their results reaches a successor.
8. **Main sessions end at the end of their turn.**
   The hub orders the end, and the final archive comes first.
   Measurable: no main session rests longer than the time between the end of a turn and the end (an open point below), and every ended main session has a complete final archive.
9. **The remaining pauses become ends.**
   The credit pause, the model pause and the rest of a waiting subagent become an end with an archive and a continuation the hub orders.
   The states `suspended` and `resuming` and the refusal `vm_full` are removed.
   Measurable: no session is `suspended` or `resuming`, and neither the states nor `vm_full` exist in the contracts.
10. **The device is left as before.**
    The guest removes every ended agent right after its final export.
    A session VM without a live agent is deleted after its uploads.
    The remains per device are reported.
    Measurable: no stopped VM exists, and the report of remains is empty on every device.

## What this record changes in earlier texts

Each text below carries an amendment of 2027-01-02 in its own form, at the sentence it replaces or in its header.
Until the named step is merged, the text describes the built state.

- [ADR-088](088-full-subagents-and-limits-as-settings.md) section 1: a child is not ended after its turn, is suspended when idle and is resumed by the next instruction.
  Superseded for the target design; steps 2 to 7 build the change.
- [ADR-072](072-session-context-resume.md) sections 1, 4 and 6: the fast path of an idle or suspended session on the same VM, no checkpoint for subagent sessions, and one checkpoint kept per task.
  Every agent gets a final archive, kept per conversation; steps 4, 5 and 8.
  Step 4 is built for subagents (pull request #5835).
- [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md) addendum 1, point 7: the refusal `vm_full` for a resume tied to its VM.
  It falls away with the last suspend; step 9.
- [ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) section 3: a subagent that waits for its next try rests after 7 of the 8 hours of its unit.
  The wait becomes an end with an archive, and the hub orders the continuation; step 9.
- [ADR-062](062-prepaid-credit-and-usage-billing.md) section 6 and [ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) section 4: the credit pause and the model pause suspend a main session.
  Both become an end with an archive and a continuation the hub orders; step 9.
- [ADR-093](093-workgroup-vms-follow-the-golden.md) section 1: the hold reason `subagent`, and paused sessions that are carried over a switch of the golden.
  Once nothing rests, a switch carries nothing over; steps 6, 8 and 10.
- [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 5: the hub ends a review subagent 15 minutes after its verdict, only where the hub leads.
  Generalised to every finished subagent; step 2.
- [ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md): the device removes what a task left only once the task is closed.
  The removal follows the end of each agent; step 10.
- The specification keeps describing the built state and names the target in a dated note: [05-runner.md](../spec/05-runner.md) sections 6.3, 6.6 and 13, [03-api.md](../spec/03-api.md) section 4.6.3 and [02-data-model.md](../spec/02-data-model.md) section 2.4.1.
- The decision notes [KOR-33](../decisions/KOR-33.md) and [KOR-45](../decisions/KOR-45.md) name the change at the decisions it touches.

## Open points

These points are not decided.
Each is decided before the step that needs it, and none of them is settled by this record.

1. What happens when the final export reports unsaved files: the end waits, the hub orders one turn that commits and pushes, or the agent ends with the loss named.
2. Whether a device may keep a cache of git objects that belongs to no agent.
3. How long the archives of children stay at the hub.
4. Whether reopening a window on an ended agent starts a successor.
5. The time between the end of a turn and the end of a main session, until the cost of a restore is measured.
6. How the final archive of the hosted orchestrator's session is sealed.
   This point was found while this record was written and is no part of the owner's decision.
   Today that session has no checkpoint, because it reads every scope of its user and a checkpoint under its workgroup's key would show that to every reader of the workgroup ([05-runner.md](../spec/05-runner.md) section 17.6).
   The rule names no exception for it, so step 8 needs this answer before it covers that session.

## Consequences

- An agent that did its job no longer fails at a runtime limit, and a finished session is counted as finished.
- A device holds only what live agents need, so the disk of a device is bounded by the running work and no longer by its history.
- Every follow-up pays for a restore: the start of a successor and the first turn on a restored conversation.
  Steps 5 and 8 measure that cost, and open point 5 waits for the figure.
- The hub holds the archive of every conversation, also those of children, which it did not hold before.
  Its storage grows by them, and open point 3 decides how long they stay.
- A parent no longer has to end its children, and a child no longer ends because its parent ended.
- The states `suspended` and `resuming` leave the data model, the API and every page with step 9.
- Work that nobody committed and pushed is named at the end and is not carried by the platform, as today for a checkpoint ([E-67](../KONZEPT.md#e-67)).
- Each step brings its own tests and its changes of the specification, the contracts and the runner version.

## Alternatives considered

- **A shorter idle time for resting agents.**
  It would leave the suspended state, the stopped VMs and the resume tied to a VM, and a device would still decide by a timer.
- **End subagents only and keep main sessions resting.**
  The rule names every agent, and a resting main session leaves the same remains on a device as a resting child.
- **Keep stopped VMs for a fast resume.**
  Stopped VMs take disk space that running work needs, and they can keep a new start from getting room.
- **Let the device clean up by itself.**
  A device decides nothing ([E-76](../KONZEPT.md#e-76)), and the hub is the only place that knows whether an archive is complete.
