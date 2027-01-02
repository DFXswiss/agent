# ADR-093: Workgroup VMs move to the current golden by themselves, paused sessions move with them

Status: Accepted (2026-11-25)
Amended by the [ADR-072 addendum 2026-12-12](072-session-context-resume.md#addendum-2026-12-12-a-checkpoint-holds-no-workspace) (rule E-67, the hub stores no copies of code): a checkpoint carries no workspace, so a paused session's files are no longer carried over to the new VM - the session checks its repositories out from git again;
a checkpoint is complete when git holds the whole workspace (`git`), one with work git does not hold (`git_unsaved`) holds the switch (`workspace_incomplete`).
The Context (its list of the checkpoint's work, the table "What a checkpoint carries" and the paragraph after it), §§1 and 4 and the Consequences below are marked where they describe the state before.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the idle time of a session (`SESSION_IDLE_SECONDS`) is the hub's `idle.session_s` and the checkpoint limit (`CONTEXT_WORKSPACE_MIB`) the hub's `context.workspace_mib`, sent in the device state's `decisions`.
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): §1: once no agent rests, no paused session moves with a VM and the hold reason `subagent` falls away ([addendum PR-5806](#addendum-pr-5806-2027-01-02-once-nothing-rests-a-switch-carries-nothing-over)).

- [KONZEPT](../KONZEPT.md): [Idee 40](../KONZEPT.md#k-idee-40), [Idee 39](../KONZEPT.md#k-idee-39), [Idee 32](../KONZEPT.md#k-idee-32), [E-02](../KONZEPT.md#e-02), [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: Workgroup VMs move to the current golden by themselves: once every session on an outdated VM is a paused main session with a complete checkpoint the new VM is made ready and only then the old one deleted; the sessions are restored there at their next prompt; holds are visible with since-time; a member with administration rights can ask for it now (command and button)
  Since the addendum of 2026-12-22 the new VM is left stopped, and a VM without paused sessions gets none.
  Since the addendum PR-4761 the hub says whether a parent on another device rests, and `vm-pool` notices a stopped VM whose instance is gone.
  Since the addendum PR-5102 a running job keeps a resting child.
  Since the addendum PR-5503 a job that starts and one below the child on another device keep it as well.
  Since the addendum PR-5608 this also holds over a restart of a daemon and for a child that stopped without its guest.
  Since the addendum PR-5764 the work VMs themselves keep the hold over a restart, and a long job list hides no running job.
  Since the addendum PR-5895 a VM only the disk keeps from its switch goes first, and one held longer than a day is reported.

Implements [Idee 40](../KONZEPT.md#k-idee-40) (the original session with its full context continues, also on another
VM), [Idee 39](../KONZEPT.md#k-idee-39) (a VM is kept while sessions use it), [Idee 38](../KONZEPT.md#k-idee-38)
(deterministic choice), [Idee 32](../KONZEPT.md#k-idee-32) (autonomous first: nobody has to act),
[E-02](../KONZEPT.md#e-02) (say clearly what waits instead of failing), [E-04](../KONZEPT.md#e-04) and
[E-26](../KONZEPT.md#e-26) (the switch by hand is a command as well as a button), [E-19](../KONZEPT.md#e-19) (exclude
the class: no workgroup stays on an old golden because it is used) and [E-25](../KONZEPT.md#e-25) (no new protective
checks).
Builds on ADR-072 (context checkpoints and restore on another VM), ADR-075 (resource choice) and KOR-67 (a
device builds its golden).

## Context
- A workgroup VM was replaced by a clone of the newest ready golden only at its next start, only while it was stopped
  and only when no session on it was `suspended` (05-runner.md section 3.3 level 3).
  A used workgroup always has
  suspended sessions, so its VM never moved: in operation (2026-11-25) the VM of the DFX workgroup ran on the golden
  of 2026-11-24 14:16 although eight newer ones had been built, and the first real task there used old rules and
  tools (test runs, browser tools, speaker line, `merge_base`).
- The rule dated from before ADR-072: the files of a paused session lived only on its VM.
  Since KOR-33 the runner
  checkpoints every main session (transcript, and until the ADR-072 addendum of 2026-12-12 also its workspace) when it becomes `idle` or `suspended`, every 10 min while
  it works and before its VM is stopped or deleted, and a session resumed on another VM is restored from that
  checkpoint (`prompts.resume`, `contexts.restore`).

### What a checkpoint carries (checked in the code, KOR-70)
- Part of a paused session: Conversation (transcript, todos, companion directory)
  - In the checkpoint?: yes, complete lines; Claude Code's file history not since the ADR-072 addendum of 2026-12-08
  - Evidence: `agent_guest.contexts._transcript`, `complete_length`, `agent_runner.contexts.gitpart.HISTORY`
- Part of a paused session: Workspace files, also never committed ones
  - In the checkpoint?: **no, since the ADR-072 addendum of 2026-12-12** (the hub stores no copies of code): the checkpoint carries the reference of the repositories (`git.json` v2) and the paths and counts of what git does not hold (`unsaved`); the restored session checks its branches out with `github.checkout`.
    A paused session with unsaved work holds the switch (`checkpoint_state` `git_unsaved` -> `workspace_incomplete`), so no switch loses it unseen; until 2026-12-12 a walk of the file system carried them
  - Evidence: `agent_guest.contexts.unsaved`, `agent_runner.contexts.gitpart.strip`, `agent_runner.contexts.store.COMPLETE_STATES`
- Part of a paused session: Repository state
  - In the checkpoint?: as a reference only since 2026-12-12 (repository, branch, pushed commit, an unpushed one); a checkout is a plain tree without `.git` (`github.checkout`, `files/import`); `.git` can never exist in a workspace (`policy.PROTECTED_DIRS`), commits and pushes are platform operations
  - Evidence: `agent_runner.contexts.gittree.tips`, `agent_runner.github.checkout`, `agent_guest.policy`
- Part of a paused session: Large workspaces
  - In the checkpoint?: no workspace is carried since 2026-12-12; above `files.MAX_ENTRIES` (100 000 entries) the unsaved files are not counted (`unsaved` absent, state `git_unsaved`)
  - Evidence: `contexts.unsaved`, `context.json`
- Part of a paused session: Links, devices, FIFOs, files of another owner, unreadable entries, protected names
  - In the checkpoint?: not carried.
    Since 2026-12-12 counted as unsaved with their paths: a link like a file whose content is its target (a tracked link git holds is saved), a device, FIFO, file of another owner or unreadable file or directory as `unread`; only protected names (`.git`, `.claude`, `CLAUDE.md`, `AGENTS.md`), which no session writes, are not counted.
    A checkpoint sealed before counted the entries it left out (`workspace_omitted`)
  - Evidence: `contexts._UnsavedWalk`, `gitpart.UnsavedCount`, `archive.Context.workspace_state`
- Part of a paused session: Background processes of the session
  - In the checkpoint?: no - but they do not survive a pause either: the guest stops the session's unit when it suspends the session
  - Evidence: `agent_guest.sessions` (suspend)
- Part of a paused session: The session's home outside the conversation's own files (caches, tools installed there, Claude Code's project memory or plans below `.claude`)
  - In the checkpoint?: no - tool state; the new golden brings the tools.
    The same holds for every restore on another VM since KOR-33
  - Evidence: `agent_guest.contexts` (`TRANSCRIPT` members)
- Part of a paused session: Work VMs (test, browser) of the session
  - In the checkpoint?: not needed: separate Lima instances, not tied to the workgroup VM; the mirror is synchronised again by its manifest
  - Evidence: `workvm.manager`, 13-work-vm.md
- Part of a paused session: Child sessions (subagents)
  - In the checkpoint?: no checkpoint; a child is never moved from the VM it runs on (since ADR-075 addendum 9 that is not necessarily its parent's: a new child is placed by the rules of every session)
  - Evidence: `prompts.resume` (child sessions), ADR-088
- Part of a paused session: Whether a checkpoint was complete
  - In the checkpoint?: stored since migration 0034 as `checkpoint_state`; the log line `checkpoint_taken … workspace=<git, git_unsaved or a state of before> … workspace_files=… stored_workspace_bytes=0 … unsaved=<count or unknown>` (until 2026-12-12: `workspace=… omitted=…`);
    a request that ended without a checkpoint (`dropped`: transcript too large, export refused, eight failed attempts) left the older checkpoint in place as if it were current
  - Evidence: `checkpoint.Checkpointer._checkpoint`, `store.drop_due`
- Part of a paused session: The main orchestrator session (ADR-082)
  - In the checkpoint?: never checkpointed and never suspended while it is the orchestrator (the hosted orchestrator's: paused for a move once its state is kept, ADR-320 §4)
  - Evidence: `0031_orchestrator.sql`, `store._NOT_ORCHESTRATOR`

The reason "unsaved files of paused sessions would be lost" no longer holds for main sessions whose newest checkpoint
is complete; it still holds for an incomplete workspace - before the ADR-072 addendum of 2026-12-12 one too large or
partly left out; since then a checkpoint `git_unsaved`: work git does not hold (changed, deleted, outside or unread
entries), or a workspace that could not be counted (05-runner.md section 3.6, `workspace_incomplete`) -, a checkpoint
that is due, missing or dropped, for child sessions (they have their own workspace and no checkpoint) and for the orchestrator
session (it never pauses).
That is the rule below.

## Decision

### 1. When a VM is ready to move
A live workgroup VM whose `golden_version` is not the newest `ready` golden of the device is **outdated**.
It is
**ready** when every session on it that is not `stopped` or `failed` is a main session in state `suspended` whose
checkpoint is complete:

- no checkpoint of it is due (`runner.context_session.due_at` NULL),
- its newest checkpoint request ended with a checkpoint (`archive_sha256` set and not `dropped`) whose newest object is
  in the local cache (`runner.context_object` of kind `context`, any state: the local copy is complete; the newest
  object of every task is never evicted) and no restore from that object failed on this device before
  (`restore_failed`),
- the workspace of that checkpoint was `full` or `empty` (new column `runner.context_session.checkpoint_state`,
  written with every taken or identical checkpoint, `dropped` when a request ended without one, migration
  `0034_golden_switch`); since the ADR-072 addendum of 2026-12-12 also `git` - a checkpoint without workspace whose
  workspace git held completely (`agent_runner.contexts.store.COMPLETE_STATES`).

Otherwise it is **held**, with one entry per cause (`holds`, at most 16, sessions in ID order):

- `reason`: `session_active`
  - Who holds: a session that is not paused (`session_id`), also the orchestrator session; since the addendum of 2026-12-04 also a paused session whose agent unit still runs in the VM (`session_id`), or - without `session_id` - a VM whose agent units cannot be read at the stop
  - Ends when: it is paused, stopped or failed; its unit ended; the read answers or `MAX_UNREAD` passes went by
- `reason`: `subagent`
  - Who holds: a child session on the VM that is not stopped or failed (`session_id`): it has its own workspace and no checkpoint, and it never moves (ADR-088).
    Since ADR-075 addendum 9 no new child is placed on an outdated VM while another VM can be had, so this hold ends without new ones taking its place
  - Ends when: its turn ends (an older guest), its parent stops it or ends, the task is closed or the runtime setting is reached
  - Amended 2027-01-02 ([ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109)): this hold is replaced for the target design; a child is ended when its job is done, so none rests on an outdated VM
- `reason`: `checkpoint_due`
  - Who holds: a paused session whose checkpoint is still due (`session_id`)
  - Ends when: it is taken
- `reason`: `checkpoint_missing`
  - Who holds: a paused session without checkpoint or without its local object (`session_id`)
  - Ends when: a checkpoint is taken
- `reason`: `workspace_incomplete`
  - Who holds: a paused session whose newest checkpoint left (part of) the workspace out (`session_id`); since the ADR-072 addendum of 2026-12-12: whose newest checkpoint is `git_unsaved` - work git does not hold, or not counted
  - Ends when: a later complete checkpoint (`git`: everything committed and pushed) or the session's end;
    a workspace that could not be counted (too many entries, a walk the kernel broke off, no trees sent to the guest, or an older guest's export that left its workspace out above `CONTEXT_WORKSPACE_MIB`, `omitted_too_large` - every cause in 05-runner.md section 3.6) only at the session's end - a person ends the session in its task to release the VM;
    a commit's tree the runner could not learn also ends with a later complete checkpoint once the next commit on that commit (the branch head) records a whole tree and is pushed, or after a checkout of the directory, which records a pushed whole tree and needs no push; in both cases the hold ends only when a later checkpoint is counted and complete.
    A switch by hand (section 5) does not override this hold: only `checkpoint_impossible` is forceable (addendum HOT-24 point 4)
- `reason`: `capacity`
  - Who holds: the device has no free slot for the new VM without stopping another workgroup's VM
  - Ends when: a slot is free
- `reason`: `switch_failed`
  - Who holds: the last attempt could not make the new VM ready
  - Ends when: the next attempt (5 min, doubling, at most 1 h)

`since` of an entry is the time the runner first saw the cause (`runner.golden_switch_hold`, kept across restarts).
A paused session whose checkpoint is due or missing - also one checkpointed before this migration (`checkpoint_state`
NULL) or whose final checkpoint the stop did not finish within its 120 s - gets a fresh checkpoint: a running VM is
stopped with its final checkpoints (§2), a stopped VM is started for it when a slot is free without stopping another
workgroup's VM (attempts 5 min apart, doubling, at most 1 h; the export is fast when nothing changed: `identical`).

### 2. The switch (runner, `vm.golden_switch`)
Under the workgroup's lock, so no session start chooses the VM meanwhile:

1. judge again (section 1); a running VM is stopped first (`_stop`: the retire hooks take the final checkpoints), then
   judged again - a hold now leaves the VM stopped and as it is;
2. the new VM: a pool VM of the newest golden, else a clone, assigned to the workgroup, its guest healthy
   (`running`).
   Since the addendum of 2026-12-22 the new VM is stopped again before step 3, and a VM without paused sessions gets none.
   Another workgroup's VM is never stopped for it (`capacity`);
3. only then the old VM is deleted (`limactl delete`, row `deleted`, `vm_state` with `replaced_by`), and
   `runner.golden_switch {old_vm_id, new_vm_id, golden_version, at}` is recorded.
   A failure in step 2 deletes nothing
   (`switch_failed`).

The sessions keep their `vm_id`.
Their next prompt resumes them (05-runner.md section 6.3): the old VM is gone, so the
resume chooses a VM of the workgroup - normally the new one; in a workgroup with several VMs the running one with the
most room, which may be another outdated VM that then moves in its turn - and restores the session there from its
checkpoint (ADR-072 section 7).
The restore note and the audit say so (section 4).
A session that has no checkpoint
never gets here: its VM stays as it is.

A prompt that arrives during a switch: the resume sets `resuming` without the workgroup lock, but the switch judges
again under the lock from the session rows; a session that resumes before that judgement holds the VM, one that
resumes after it waits for the lock and then restores on the new VM from the final checkpoint the switch took.
The
switch holds the workgroup's lock for the final checkpoints (at most 120 s) and the new VM (a pool VM in 0.1 s, a
clone in about 6 s); a start of that workgroup waits meanwhile - accepted, it happens once per golden.

The pass runs in task `vm-pool` after every refill (every 60 s and after every assignment) and after a desired state
that asks for a switch (section 5; reconcile step `vm_switch`, order 85).
The existing replacement at a start (05-runner.md section 3.3 level 3: a stopped
outdated VM with room) follows the same rule: it replaces a VM whose suspended sessions are all ready, and creates
the new VM before it deletes the old one.

### 3. Visibility
`vm_state` (outbox) gains the optional object `upgrade` and the optional `replaced_by` (contracts, additive):

```
upgrade: {golden_version, golden_built_at, state: "waiting" | "switching", holds: [{reason, session_id?, since}],
          sessions: [session_id]}   // sessions: the paused main sessions that move with the VM
replaced_by: vm_id                  // on the `deleted` report of a switched VM
```

The runner reports an outdated VM's status whenever it changes (`upgrade: null` once current) - only to a hub that
knows the fields: the hub's desired state always names `vm_switch` (section 5), an older hub refuses unknown fields
(`additionalProperties: false`), so a runner that has not seen `vm_switch` sends neither field (nor `moved` of
section 4) and the switch itself still happens.
The hub stores it
(`hub.vm.upgrade`, `hub.vm.replaced_by`, migration `0035_golden_switch`) and shows it to `wg:read` in
`GET /v1/workgroups/{wg}` (`devices[].vms[]` gain `golden_version` and `upgrade`).
When a switched VM is reported
deleted, a workgroup default (`wg_placement.vm_id`) or task choice (`task.placement_vm_id`) naming it names the new VM
- not needed for correctness (a deleted VM is ignored as a choice), but a member's choice stays a choice.
  The web shows on the workgroup screen per outdated VM "New version waits" with the holds ("Session … is working since
  …") or "moves when the sessions are paused", and the CLI `agent-platform wg vm-switch --wg W --vm V --preview`
  prints the same.
  Which of these applies (`upgrade.status`) and which sessions a switch by hand continues without the
  old VM's state (`upgrade.without_state`) the hub derives and serves (addendum E-58); the clients compute neither.

### 4. What the user notices
Since the ADR-072 addendum of 2026-12-12 the restore note of the moved session (`restored_line`, place `golden`) reads
"This is your own earlier conversation of this task, continued from its checkpoint of … on the new version of the
workgroup VM (it was updated while the session was paused); your workspace starts empty, because the platform stores
no copies of code - git holds it …", followed by the repositories to check out and what git did not hold.
The audit
`session.context_restored` names `workspace` `git` or `git_unsaved` with `unsaved` and the optional `moved: "golden"`;
the hub stores `context_reason` `workspace_from_git` or `workspace_unsaved` (the workspace reason comes first), and the
task shows "Continued with the full conversation; git held all of the work …".
Without the work-VM sentence of the
other places: work VMs are separate and still there.
Before 2026-12-12 (checkpoints sealed then, restored as before): the note said "your files were carried over: your
workspace was restored as it was.", the hub stored `context_reason = golden_switch` and the task showed "Continued on
the new version of the workgroup VM - files carried over."

### 5. By hand
`POST /v1/workgroups/{wg}/vms/{vm}/switch` (body `{}`, browser or agent key; `wg:read` and `org:admin` of the
workgroup's organization - the member with administration rights; `403 forbidden` without `org:admin`, `404
not_found` when the VM is no live VM of the workgroup) asks the device to switch now.
While the device reports the VM
outdated (`upgrade` set) it stores `switch_requested_at` (kept when already set) and `switch_requested_by` and sends
the device the hint `reconcile`; for a current VM it stores nothing (no new error code: `requested: false`, E-26).
Either way the write is audited (`vm.switch_requested {vm_id, device_id, requested}`).
The answer is the preview `{vm_id, device_id, golden_version,
requested, requested_at, upgrade}`: holds and the paused sessions that move along.
The desired state names the
requested VMs of the device (`vm_switch: [vm_id]`, new section, until the VM is current or deleted); the runner's
reconcile step `vm_switch` wakes the pass, which takes requested VMs first and skips the backoff of an earlier failed
attempt.
The same rules apply - a request never moves a VM with a running session or without complete checkpoints
(Abgrenzung of KOR-70); it only saves the wait.
Command: `agent-platform wg vm-switch --wg W --vm V` (with
`--preview`: only the status); button "Switch now" on the workgroup screen with the preview as confirmation.

### 6. What does not change
No VM with a running session is ever switched, and there is no new protective check (E-25).
A VM with paused sessions is deleted only once its new VM exists.
Since the addendum of 2026-12-22 the new VM is stopped again before the old one is deleted, and a VM without paused
sessions gets none.
Child sessions keep their VM.
The hub learns no content (only IDs, reasons and times).

## Remaining risks
- A restore can still fail after the switch (e.g. a Claude Code of the new golden older than the transcript's, or a
  damaged cache that the hub does not hold): the reported emergency path of ADR-072 section 7 applies.
  The rule above
  excludes what is known beforehand (a failed restore of the same object, a dropped or incomplete checkpoint).
- Child sessions hold their VM until their parent stops them or ends (ADR-088): a workgroup that keeps paused
  subagents stays on its golden, visibly (`subagent`).
  Moving them needs checkpoints of child sessions with their own
  cache rule (the cache keeps the newest object per task, a child's object would push out its parent's); left to a
  later package.
- The orchestrator session never pauses: its VM stays while it is the orchestrator (`session_active`).
  Exception
  (2026-12-10, ADR-320 section 4): the hosted orchestrator's main session, which a suspend keeps, is paused once the
  device keeps its orchestrator state, and moves.

## Consequences
- A used workgroup reaches the newest golden at the latest one pass after all its sessions are paused with complete
  checkpoints; one that keeps a session working stays and says why.
- Until the ADR-072 addendum of 2026-12-12: a session paused with a workspace above 4 GiB kept its VM on the old
  golden until its workspace was checkpointed completely or the session ended (visible as `workspace_incomplete`).
  Since then (`git_unsaved`, visible as `workspace_incomplete`, 05-runner.md section 3.6): a session paused with work
  git does not hold (changed, deleted, outside or unread entries) keeps its VM on the old golden until a checkpoint
  finds everything committed and pushed (`git`) or the session ends; a session whose workspace could not be counted
  (a walk above 100 000 entries or one the kernel broke off, no trees sent - more than `TREE_DIRS_MAX`
  directories or `TREE_FILES_MAX` paths, a body over `TREE_REQUEST_BYTES`, a repository whose commit's tree the runner
  could not learn, a `413 size_exceeded` of the request with them -, or an older guest's export that left its
  workspace out above `CONTEXT_WORKSPACE_MIB`, `omitted_too_large`) keeps it until the session ends; the one
  exception is a repository whose commit's tree the runner could not learn, whose hold also ends when the next
  `github.commit` on that commit (the branch head after its push) records a whole tree and, after that commit's push,
  the next checkpoint is counted and finds everything held by git (`git`), or, after a `github.checkout` of the
  directory, which records a pushed whole tree, when the next checkpoint is counted and finds everything held by git
  (`git`).
- E2E-69 (T1): a VM on an old golden with two paused sessions is switched; until 2026-12-12 both continued on the new
  VM with their files, since the ADR-072 addendum both continue with their conversation and check their branches out
  from git again (the task line "… git held all of the work …").

## Addendum HOT-24 (2026-11-26): nothing to save, never savable, no loop

### Finding
After release 34 three workgroup VMs had stood still on goldens of 2026-11-23 and 2026-11-24 since KOR-70, each held
by `checkpoint_missing`.
Every export for their sessions ended `checkpoint_dropped … export_refused error=not_found`.
Checked in the code:

- The route `POST /v1/sessions/{id}/context/export` came with KOR-33 (`69173353b`).
  The guest version 0.2.0 came with
  `db40d8bc8`, which does not contain that commit: 0.2.0 exists with and without the route.
  A guest without the
  route answers like for an unknown session: `http.server` turns an unknown path into `404` and the guest's
  `send_error` names it `not_found` (`agent_guest.routing`); the export route itself answers `not_found` for an
  unknown session.
- `Checkpointer._drop` wrote only `checkpoint_state = 'dropped'` and a log line; `store.mark_vm_due` made the session
  due again at every `flush_vm`; `checkpoint_holds` judged `dropped` as `checkpoint_missing`, which a fresh checkpoint
  is supposed to end (`REFRESHABLE`).
- `GoldenSwitch._refreshes` counted the starts for fresh checkpoints in memory only: after every runner restart (every
  release) three more starts and stops of each such VM, each ending `checkpoint_dropped`, `vm_flushed`.
- `VmManager._from_stopped` restarts a held stopped VM for a new session: a new task of such a workgroup ran on the
  old guest.
- A session that never completed a turn has nothing to save (the guest refuses its export `state_conflict`, the
  runner refuses its archive `context_incomplete`), but it held its VM like any other.
- A moved session without any checkpoint (`prompts.resume` on another VM, `contexts.restore.amend`) takes the
  existing path of a session without checkpoint: `context_missing`, a fresh conversation told to read the task's
  messages, audited `session.context_fallback`.
  That path works for these sessions unchanged.

### Decision
1. **Nothing to save holds nothing.**
   A paused main session holds its VM only when it has *worked*: some prompt was
   accepted for it on this device (`runner.prompt_delivery` in state `accepted`; `prompt_accepted` is what makes a
   session `working`, the guest accepts only prompts the runner registered, initial prompts included, and the rows are
   never deleted - after a store wipe `adopt_delivered` restores them -, so this holds for sessions from before this
   addendum too).
   A request that ends because the guest refuses `state_conflict` or because the archive is
   `context_incomplete`, for a session that never had a checkpoint here (no archive hash and no cached object of it),
   is stored as `checkpoint_state = 'nothing'` and holds nothing either while no new request is due.
   Such sessions
   move with the VM (`sessions`); their next prompt starts them on the new VM by the existing rule for a session
   without checkpoint (`contexts.restore`: `context_missing`, a fresh conversation that reads the task's messages,
   audited).
   A due checkpoint of a session that never worked keeps no stopped VM from being replaced (`vm_pending`).
2. **Never savable is remembered.**
   An export refused `not_found` or `size_exceeded` ends the request
   `checkpoint_state = 'impossible'` with the reason (`impossible_reason` `export_refused:<error>`), the number of
   accepted prompts at that moment (`impossible_turns`) and the VM (`impossible_vm_id`; migration
   `0037_checkpoint_impossible`); the judgement is `checkpoint_impossible` while the session is on that VM - after a
   move its new guest may well export it, so there the mark no longer counts (independent review).
   Both refusals stay as long as the guest stays: `not_found` from the running guest of the
   session's own VM means the guest does not know the session or has no export route (it keeps its sessions in its
   state database), and a transcript over its limit only grows.
   *Why not the guest version:* 0.2.0 exists with and
   without the route; a version rule would be wrong in one direction or the other.
   The guest's own answer for this
   session is the evidence.
   *Not* impossible (design review): the guest's `unavailable` (a passing fault, now
   postponed like an unreachable guest), attempts that ran out (unreachable guest, missing epoch key: passing causes),
   other refusals and refused archives - they stay `dropped` (`checkpoint_missing`); the bounded, persisted refreshes
   of point 3 keep them from looping.
   This narrows the package's example "aufgebrauchte Versuche" on purpose: a
   passing fault must not freeze the last turn of a session that worked.
3. **No loop.**
   - `mark_due`, `mark_periodic`, `mark_vm_due` (so `flush_vm`) and therefore `due_on_vm` leave out a session whose
     state is `impossible` while it has no more accepted prompts than `impossible_turns` and is still on that VM: once
     it works again or moved, its next pause makes it due again, and a successful checkpoint replaces `impossible`.
   - A VM with a `checkpoint_impossible` hold is neither started for fresh checkpoints nor stopped for a switch: a
     fresh checkpoint cannot end that hold.
     Only a stopped VM whose holds are all `checkpoint_due`/`checkpoint_missing`
     is started for them.
   - The counters of the switch survive restarts: `runner.golden_switch_attempt (vm_id, kind refresh|failure, count,
     reason, next_at)` and the requests by hand taken over, `runner.golden_switch_request (vm_id, requested_at)`, so
     a desired state after a restart is no new request; a request without a time (a hub before this addendum) is
     stored once and never new again while it is listed.
     A start without a free slot counts no attempt (it was not
     tried); the refresh attempts start again when a request is new or newer, or when the VM ran for its sessions
     (new work may have changed what is due).
4. **The VM stays unless a member asks, and a request covers only what the member saw.**
   Without a request a VM held
   by `checkpoint_impossible` stays as it is (KOR-70 goal 2), and `_from_stopped` restarts it for a new session as
   before (the package excludes changes to the choice of a VM).
   A request by hand (`vm_switch`, command and button)
   covers the `checkpoint_impossible` holds the device had *reported* to a hub of `vm_upgrade_version` 2 before the
   time of the request: the hub sends that time (`vm_switch_at`, the newest `POST .../switch`, which now sets
   `switch_requested_at` to its own time instead of keeping the first), the runner compares it with the time it
   first reported the hold to such a hub (`runner.golden_switch_hold.reported_at`, set only for the holds the status
   listed).
   Such a hub gets up to 64 holds (`vm_upgrade.holds`, before 16 - the incident's VM had 30 such sessions),
   those a request does not cover yet first, so a VM with even more converges with further requests.
   A session that
   becomes impossible after the request (e.g. a new task that ran on the old guest meanwhile), or one never listed,
   holds the VM until a member asks again - the confirmation always named the sessions it moves (design and
   independent review).
   The hub's and the device's clocks differ by the usual skew; a hold reported in the seconds
   around a click may need one more request.
   All other
   holds still apply: a working session or a child is never moved; due or missing checkpoints are refreshed first.
   The covered sessions continue without the state of the old VM: from the newest checkpoint the device has of them
   or of their task, else as a fresh conversation that reads the task's messages - the existing restore rules.
   A request covers nothing with a hub below `vm_upgrade_version` 2: such a hub cannot show the hold and its
   consequence before the member confirms.
5. **Visible.**
   The hold reason `checkpoint_impossible` (`session_id`, `since`) carries the optional `checkpoint_at`:
   the time of the checkpoint the session would continue from (the newest cached one of the session, else of its
   task; absent: it starts fresh), answered by the contexts area through the new optional retire hook
   `fallbacks(context, row, session_ids)`.
   Compatibility: the hub's desired state names `vm_upgrade_version: 2`
   (always); a runner sends the new reason and field only to such a hub and reports `checkpoint_missing` without
   `checkpoint_at` to an older one, which refuses unknown values.
   The web shows the hold in German and English
   (what is missing, that the VM stays, what a switch means), and the confirmation of "Switch now" lists the sessions
   that continue without the old VM's state, with their checkpoint time or "fresh".
   The CLI preview prints the same
   status (`upgrade.holds[].checkpoint_at`).
6. **Tests** (goal 4): units for the judgement with the new outcomes, the classification of export refusals, no
   renewed due state (`mark_due`, `mark_periodic`, `mark_vm_due`), the persisted counters across a new
   `GoldenSwitch` (a runner restart); integration with the runner's PostgreSQL: a stopped VM on an old golden with a
   never used paused session switches in the next pass and the session resumes on the new VM without checkpoint; a
   VM with a never savable session stays, is not started after a restart, and a request by hand moves it; the hub's
   `vm_switch_at` and `vm_upgrade_version`; web: the hold text and the confirmation.

### Consequences
- The VM with only a session that never worked moves in the first pass after the update.
- The VMs whose sessions worked but whose guest has no export route are started at most `MAX_REFRESHES` times once
  more (their `dropped` rows from before cannot tell why they were dropped); the first refused export makes each
  session `impossible`, and from then on the VM is neither started nor stopped for the switch, also after restarts.
  It stays on its golden, visibly, until a member switches it by hand.
- A session that is moved by hand loses what its old VM held since its last saved checkpoint (or everything when
  there is none); the confirmation says so before.
- Remaining risks: (a) a new task of a workgroup whose stopped VM is held by `checkpoint_impossible` still starts on
  that VM and its old guest (the package excludes changes to the choice of a VM, `_choose`; the hold is visible and a
  switch by hand ends it); its work cannot be checkpointed there either and becomes `checkpoint_impossible` itself.
  (b) A guest fault that the guest reports as `state_conflict` (no Claude session ID recorded, unreadable transcript
  directory) for a session that never had a checkpoint counts as `nothing` - the package's rule; such a session then
  continues fresh after a switch, like one whose first turn never completed.

## Addendum HOT-38 (2026-11-30): rolling guest update, minimum guest stand, clean-up

### Finding
After release 37 the device ran VMs on three guest stands (goldens 0.2.0 of 2026-11-24, 0.7.0, 0.12.0).
The VM on 0.2.0
could not serve the new runner (`speaker_unsupported`, `server/discover` refused `method_not_found`, context export
`not_found` with outcome `impossible`); the release's operational test got no answer from it within 240 s. Section 1
moved a VM only when every main session on it was `suspended`, so an `idle` session - one that had just answered -
kept its VM; a guest without the export route kept it until a member switched by hand.
Goldens were removed only by
`image retire`: 22 instances of six older stands stayed on disk.

### Decision
1. **Idle sessions do not hold** (section 1).
   `idle` counts as not working, like `suspended`.
   Once nothing else keeps
   an outdated VM, the switch pauses its idle main sessions (retire hook `pause`, `prompts/vm_retire.py`: the guest's
   `suspend`, as after `SESSION_IDLE_SECONDS`; never a session with an open prompt, the main orchestrator's session -
   except, since 2026-12-10, the hosted orchestrator's one the hub marks `orchestrator_kept` whose state the device
   keeps (ADR-320 section 4) - or a session a person's terminal is attached to, ADR-544),
   judges again, stops the VM with the final checkpoints of its main sessions and replaces it; the sessions continue
   on the new VM at their next prompt.
   A session that cannot be paused holds the VM as `session_active` (unchanged
   report); a working session is never touched and no session is ended.
   Child sessions hold as before.
2. **Minimum guest stand** (`vm.guest_stand`, `MIN_GUEST` 0.3.0 = `guest_features.CURRENT`, the oldest stand the
   runner still adapts to; every guest from it has the export route).
   While the newest ready golden reaches it,
   `ensure_vm` never starts or resumes a session on a VM below it (`vm.guest_unsupported`): the session gets a VM of a
   supported guest (running, stopped or new), or `capacity_exhausted` when the hub allows no further VM - it waits
   visibly instead of hanging.
   A device whose golden is still below the minimum is unchanged.
3. **Guests without the export: replace when the context is there** (extends HOT-24 point 4).
   On a VM below the
   minimum the switch covers `checkpoint_impossible` by itself when no session on the VM works (all paused, idle ones
   paused first, no child) and each such session has a checkpoint of itself or its task to continue from
   (`fallbacks`); `vm.guest_outgrown` is logged.
   No export through another path: the guest's export route is the
   only source of an archive the restore accepts (`archive.inspect`), a copy out of the VM would bypass the guest's
   export rules and could only be tested against old builds that cannot be rebuilt, and such a VM can no longer serve
   any session.
   A session without any checkpoint still needs a request by hand.
4. **Clean-up** (`vm.golden_cleanup`, task `vm-pool`, at most every 10 min): a `retired` golden that no VM names is
   removed (instance, then row and build record), except the previous golden (the newest other one).
   Since 2026-12-26 the previous golden is removed as well, each once two passes in a row found it unused (rule E-96, amendment of 2026-12-26).
   Nothing is
   removed while a release runs (build lock taken, or a `building` row); the lock is only probed.
   A shared cache is
   never deleted.
5. **Figures**: `status` (`runner.status.golden`, `runner.status.goldens`) and `doctor` (`guest_stand`,
   `golden_disk`): VMs per golden and guest stand, supported or not, the role of each golden, disk space.
6. **A missing instance is rebuilt, not probed in a loop.**
   When `limactl stop` finds the instance of a workgroup VM
   gone (moved aside by hand, deleted outside the runner), the VM is no longer put back to `running`: its row is
   deleted at once (`vm.instance_missing`), and the pool task makes a fresh VM of the newest golden for the workgroup
   (`rebuild_pass`: pool or clone, never by stopping another workgroup's VM; recorded as the successor in
   `runner.golden_switch`; `vm.rebuilt`, or `vm.rebuild_waiting` until a golden and a slot are there).
   Since the addendum of 2026-12-22 a lost VM on which no session waits to continue gets no new VM (`vm.rebuild_unneeded`).
   The sessions
   keep their `vm_id` and continue from their checkpoints on the new VM at their next prompt.
   Before, the health
   probe restarted it, flushed nothing, failed `lima_instance_missing`, put it back and started over (48 lines in a
   few minutes after release 37).
   A VM made for one task (ADR-112) is only deleted.
7. **Replacing a VM by hand on the device.**
   `agent-runner vm replace VM_ID` stores a request
   (`runner.vm_replace_request`, migration 0045; the answer names how many sessions work and how many move); the pool
   task carries it out with the steps of section 2 also for a VM on the newest golden (`GoldenSwitch.replace`): idle
   sessions paused, final checkpoints at the stop, a fresh VM of the newest golden, then the old one deleted.
   Since the addendum of 2026-12-22 the new VM is left stopped, and a VM without paused sessions gets none.
   The
   request waits while a session works or another hold applies, and ends once the VM is gone.
   No `upgrade` status is
   sent for a VM on the newest golden.
   While the request waits the VM is closed for new sessions like after
   `agent-runner vm cordon` (ADR-075 addendum 10), so the placement no longer keeps it busy.

### Consequences
- After the next release every VM whose sessions rest moves within one pass; one on a guest below the minimum moves
  when its sessions rest and have a checkpoint, and gets no new session meanwhile.
- A device keeps at most the current golden plus the ones still in use (until 2026-12-26 the previous one as well).
- Remaining risks: an idle session paused for a switch that then fails for lack of a slot stays suspended (its next
  prompt resumes it, on the old VM or a new one); a resumed session that leaves a VM below the minimum loses what it
  did there since its last checkpoint (its guest could not export it; the old VM stays until the switch).

## Addendum PR-540 (2026-12-03): a resting child of a resting parent never pins its VM

### Finding
After the rollout of a new golden an operator asked to replace four workgroup VMs on three older goldens
(`agent-runner vm replace`); another request was a day old.
Five hours later none was carried out.
The holds were
almost all `subagent`: child sessions `suspended` whose parent was `suspended` as well (two of them never prompted).
One such VM was already `stopped` by the idle pass and waited on a single child; another had three children plus one
idle main session.
Section 1 and the `subagent` row above say why: a child has no checkpoint, so it never moves, and it
ends only with its turn, `subagent.stop`, its parent's end, the task's close or the runtime setting
(`golden_switch.py`, `SESSION_HOLDS`; 05-runner.md section 3.6).
A suspended parent does none of these, and a suspended
child is resumed only by its parent's next instruction, so a resting task pinned its VM - and its old guest - for an
unbounded time; the automatic switch and a request by hand alike.
The idle main session's `session_active` hold is
only what the status shows before the pause (the preview never pauses): the pass pauses it only once nothing else keeps
the VM (HOT-38 point 1), which the children prevented.

### Options
1. **Checkpoints for children** (the way the remaining risks above name): export and restore of a child's transcript
   and workspace, a cache rule of its own (the cache keeps the newest object per task; a child's object would push out
   its parent's), a resume of a child on another VM (`_stays` keeps it on its own VM today, `stay=subagent`), and new
   holds for its checkpoints.
   Keeps everything, but it is the largest change by far, touches the guest's export, the
   cache and the placement, and a guest that cannot export (HOT-24) would still hold.
   *Changed by ADR-364 addendum 1:
   the stay is named `stay=subagent_resume`, and the child resumes on its own VM only with room for itself
   (`Room.takes_resume`), else it waits (`vm_full`, `runner.alert vm_full_wait`).*
2. **End a resting child of a resting parent when its VM moves**, the way its parent's end does: a mechanism that
   exists (`Turns.parent_ended`, `sessions.stop.stop_session`).
   Chosen.
3. **A bounded wait, then the same end**: adds a clock and a persisted start time per hold for no gain - a suspended
   child of a suspended parent cannot become active before its parent resumes, so waiting longer keeps nothing more.

### Decision
1. **Resting child.**
   A child is *resting* when it is `suspended` and its parent is `suspended`, ending or ended
   (`stopping`, `stopped`, `failed`: its end ends the child anyway - and a grandchild whose parent the same step ends
   still rests), or `idle` on the same VM (the switch pauses that parent first), and the subagents area does not keep
   it (new optional retire hook `rests`, `Turns.rests`): not while its lock is held or an instruction waits, nor while
   its parent waits for a prompt (the exception of the idle suspend, `queue.sessions_with_open_rows`) or for the
   continuation of a turn the platform interrupted - an open, `interrupted` credit pause (`billing.pause`) or model
   pause (`model.pauses`), or a continuation after a retryable model error that is still due (`runner.turn_retry`,
   `model.retry`): such a parent rests in appearance but continues by itself, it works.
   The same holds for every
   ancestor above the parent, which must be known, not kept for these reasons and `suspended`, ending or ended (since
   ADR-075 addendum 9 a child need not run on its parent's VM, so a grandchild here may have a suspended parent
   elsewhere whose own parent works and may instruct it).
   `judge` reads the parent's
   state with the sessions of the VM (`records.sessions_on`) and asks the hook; `Verdict.resting` lists such children,
   so the switch acts on the same criteria as the end (below); their `subagent` hold is reported as before.
2. **Ended last, only when it frees the VM.**
   A resting child does not count while the switch checks whether
   anything else keeps the VM (`Verdict.blocking(releasing=True)`) - before the pause of idle sessions, before a
   refresh of a stopped VM and after the stop of a running one.
   It is ended only as the last step, once the VM is
   stopped and nothing else keeps it, through the new optional retire hook `release` (`subagents/vm_retire.py`,
   `Turns.release`); the switch judges again and then makes the new VM.
   Since the addendum of 2026-12-22 it makes none when no paused session moves with the VM.
   Nothing is ended while another hold remains
   or a step before can still leave the VM where it is (a refresh without a free slot, a hold found by the final
   checkpoints of the stop).
   On a VM below the minimum guest stand a resting child no longer prevents `outgrown`
   (HOT-38 point 3).
   What remains: making the new VM fails after the end (`capacity`, `switch_failed`): the children
   stay ended and the VM moves at the next attempt (section 2's backoff), since nothing else kept it.
3. **The end.**
   `Turns.release`, per child, takes the child's own lock unless it is held (an instruction is handed
   over under it, and a resume under it waits for the workgroup's lock that the switch holds - never waited for) and
   checks the same as `rests` again, and that the parent is `suspended`, ending or ended.
   Then `stop_session`, as
   `subagent.stop` and a parent's end: on the stopped VM `stopped` at once, the VM is not started for it.
   Logged
   `released child_session_id= parent_session_id= vm_id= stopped=` and `vm.golden_released {vm_id, children,
   resting}`.
4. **What the parent sees** at its next prompt: a `subagent.finished` notice of its own for this end - the child was
   suspended only after its last turn ended and was handled and pinged, so the end gets a ping ID distinct from its
   turns' (`released_ping_id`; the settled end repeats the last turn's ID, which the guest drops as known);
   `get_subagent_result` answers `stopped` with the last turn's `final_text` and `instruction_id`;
   `subagent.instruct` is refused `not_found` and `subagent.stop` answers `stopped`, as for any child that ended.
   Its
   result and everything it pushed through the platform stay.
   Lost are the child's conversation and what only its
   own workspace held - the same as at a parent's end, accepted there since ADR-088; a parent that needs the child
   again requests a new one.
   No reason is added to the end: `get_subagent_result` and the session states carry none
   for any end of a child, and a new one would be a contract change for one case.
5. **Holds that stay.**
   A child that works or is `idle` (its own idle time suspends it first, never while an
   instruction waits), one whose newest instruction has not ended or whose lock is held, and a child whose parent
   works, is idle on another VM, waits for a prompt or a platform continuation, or is unknown to the store hold the
   VM as before, and the switch neither pauses, starts nor stops the VM for them (section 2, step 1): the parent may
   instruct it any moment.
   Changed by the addendum PR-4761: a parent unknown to the store holds the VM only until the hub says that it rests.
6. **The bound.**
   The subagent holds of a resting task end in the next pass of task `vm-pool` (60 s) after its
   sessions rest, nested children included.
   A child rests `AGENT_RUNNER_SESSION_IDLE_SECONDS` after its last turn
   ended; its parent the same time after its own turn (at once when it is idle on the VM that moves).
   The VM moves in
   that pass unless another hold or step of section 1, HOT-24 and HOT-38 keeps it (checkpoints to refresh, at most
   `MAX_REFRESHES` starts; `workspace_incomplete` and `checkpoint_impossible` until a request by hand covers them;
   `capacity` and `switch_failed` with their backoff of 5 min to 1 h) - those keep it exactly as before this
   addendum.
   A request by hand (`vm_switch`, `vm replace`) and the automatic switch use the same path
   (`GoldenSwitch._switch`).
7. **A stopped VM.**
   With this the holds of a stopped VM are those of sessions that can still run on it - a child of a
   parent that works (it resumes on its own VM and restarts it, `stay=subagent`) - and the checkpoint holds of
   sections 1 and HOT-24; a resting child no longer keeps a stopped VM, and it is ended without starting the VM.
   *Changed by ADR-364 addendum 1: the stay is named `stay=subagent_resume`; the restarted VM takes the child only
   with room for itself, else it waits (`vm_full`).*

### Consequences
- The VMs of the finding move in the pass after the update: their children rest with suspended parents.
- No new contract field, hold reason or status value: the `subagent` hold is reported until the child ended.
- Tests: the judgement and the switch with resting children on a stopped and a running VM (idle parent paused first),
  parents that ended, the holds that stay (working or idle child, parent working, idle elsewhere or unknown, another
  hold), no end while a refresh finds no slot or the stop finds a hold, an end that fails, an outgrown guest, the
  request by hand (`vm replace`) with a working child first, the retire hooks, and the end in the subagents area with
  what the parent reads afterwards, nested children in either order, a parent kept by a waiting prompt, an
  interrupted credit or model pause or a due retry continuation, every ancestor that must rest, and a held lock.

## Addendum (2026-12-04): the last check before the stop

### Finding
After release 49 a device built golden 0.36.0; a workgroup VM on 0.33.0 was closed for new sessions and is now
`stopped`.
Three main sessions that worked on it ended between 09:09 and 09:17 UTC: at 09:13 UTC the runner found the VM
stopped while the store still showed them `working` and paused them (`device_restart`, 05-runner.md section 6.3);
afterwards they failed `agent_exited` twice (the guest's report of the agents the stop had ended) and `sandbox_failed`
once (a resume).
With the store showing them `working`, section 1 holds the VM (`session_active`), and idle stop and
LRU need no active session: the evidence points to a stop the runner found rather than one it made (an instance found
not running by `reconcile`).
Which step stopped the VM is open until the device's runner log of that morning is read
(`vm.reconciled`, `vm.golden_switch*`, `vm.unhealthy_*`, `vm.idle_stopped`, `vm.lru_stop`).
The restart of the
sessions themselves is ADR-371's (its addendum of the same day).
What step 1 of section 2 does not guard against today:
it relies on the session store alone, which follows the guest's journal; an agent that still runs while the store shows
its session paused would be ended by `limactl stop`.

### Decision
1. **The last check (hardening).**
   `VmManager.stop_for_switch` takes a check (`still`) that runs after the final
   checkpoints and right before `limactl stop`; the switch passes `GoldenSwitch._still_free`.
   It reads the agent units
   that run in the VM past the session store (`VmManager.active_agents`, the read of the liveness check of HOT-51).
   A
   unit of a session on the VM that has not ended (`records.sessions_on`), or a VM that does not answer that read,
   keeps the VM **running**: the switch reports `waiting` with `session_active` (with the session ID when it is known),
   logs `vm.golden_stop_held {vm_id, reason: agent_running|agent_unknown, holds}`, and the next pass of task `vm-pool`
   tries again.
   Idle sessions paused before stay paused (their next prompt resumes them); nothing is ended.
   The store
   itself is not judged again there: every start or resume on the VM waits for the workgroup lock the switch holds.
   A VM without a live session is not read at all.
   A read that fails is counted per VM: after `MAX_UNREAD` (3) passes
   in a row the next pass stops the VM on the store's judgement alone (`vm.golden_stop_unread {vm_id, passes}`), so a
   probe that keeps failing never pins a VM on its old golden, also not against a request by hand.
   A VM left running
   keeps its mark of an unhealthy restart (the health pass still stops it for good the next time).
2. **Units of ended sessions hold nothing.**
   A unit can outlive its session (`vm_unreachable` fails sessions without
   stopping their guest sessions; other stops are not waited for).
   Such a unit, or one of a session the store does not
   know, is logged `vm.golden_stop_strays {vm_id, units}` and ends with the stop, so it never keeps a VM for ever.
3. The same path serves the automatic switch, a request by hand (`vm_switch`) and `agent-runner vm replace`
   (HOT-38 point 7), so a VM closed by `vm cordon`/`vm replace` is never stopped under a running agent either.

### Consequences
- A retired VM is stopped only when no agent of a live session runs in it; the switch may take one pass (60 s) longer.
- Contract text only: the description of `vm_upgrade_hold` names the new cases of `session_active`
  (`contracts/changes/VM-STOP-CHECK.md`); no schema, enum, vector or fixture change, and `session_active` without
  `session_id` was already allowed.
- Tests (`tests/platform/runner/vm/test_golden_switch_busy.py`): an agent unit the store shows paused, a VM that
  cannot be asked (held `MAX_UNREAD` passes, then stopped), a VM without live sessions that is not asked, units of a
  failed and of an unknown session, the kept mark of an unhealthy restart, and a resting child that does not hold.

## Addendum E-58 (2026-12-04): the hub serves the switch status and the sessions without state

Owner's rule E-58 ([KONZEPT](../KONZEPT.md), 2026-12-04): "Kann nicht sein, dass irgendwas im Frontend berechnet
wird, was ins Backend gehört."
The web client derived from the reported `upgrade` whether a VM is switching, moves at
the next pass or is held, and which sessions a switch by hand continues without the state of the old VM (HOT-24).

- `GET /v1/workgroups/{wg}` (`devices[].vms[].upgrade`) and `POST /v1/workgroups/{wg}/vms/{vm}/switch` (`upgrade`)
  serve the reported status with `status` (`switching`; `moves`: waiting without holds; `held`) and
  `without_state: [{session_id, checkpoint_at|null}]` (the `checkpoint_impossible` holds that name a session),
  derived by `agent_hub.vmswitch.service.shown` at every read from the stored report (contract
  `api/objects.json#/$defs/vm_upgrade_view`; the device's `vm_upgrade` of the outbox is unchanged).
  Nothing new is
  stored, so reports stored before carry the fields as soon as they are read.
  Since 2026-12-29 ([E-101](../KONZEPT.md#e-101)) the hub stores what it derives when the report is stored, with the numbers of the holds and sessions.
  `hub.vm.upgrade_shown` holds it, kept by a trigger (migration `20261229181000_vm_upgrade_shown`), so a read derives nothing.
- The web client shows these fields (an unknown `status` reads `held`, so a VM never reads as moving by itself); the
  agent tool prints them with `wg vm-switch`.
  What a person sees does not change.

## Addendum (2026-12-22): a switch never leaves more running VMs than it found

### Finding
After a runner release with a new golden, the switch visited every outdated workgroup VM and replaced it, also a VM on which no session lived.
Step 2 of section 2 made the new VM running (`VmManager.replacement`: a pool VM or a clone, booted and assigned), then deleted the old one, which was mostly a stopped VM that held no running memory and no promised disk growth.
Nothing stopped the new VM again before the idle stop (`VM_IDLE_SECONDS`), because the switch takes the place of a session start.
On one device the switch ran every 95 seconds until `capacity_exhausted`, and most of its switches had no session to carry over; the disk admission of the devices ran out.

### Decision
1. **No successor for nobody.**
   A VM whose final judgement lists no paused session that moves with it (`Verdict.sessions` empty, after the holds, the pause of idle sessions and the end of resting children) is deleted without a new VM (`VmManager.retire_for_switch`, `vm_state` `deleted` without `replaced_by`, `vm.golden_retired {vm_id, golden_version}` with the golden it was on).
   A running one is stopped first exactly as before (final checkpoints, the last check `_still_free`).
   A resume placed on the VM that its guest has not taken yet (`VmEnv.held`, at most `room.HOLD_S`) holds the VM as `session_active` (`judge`, `room.held_resumes`): its row still names the VM it left, so the session store alone would let the switch stop or retire the VM under it.
   The workgroup's next session start makes a VM of the newest golden as for a new workgroup (05-runner.md section 3.3 step 5).
2. **The successor stays stopped.**
   A VM with paused sessions still gets its successor, recorded in `runner.golden_switch` as before, but the switch stops it again before it deletes the old VM, unless a session lives on it (`replacement` with `running` False).
   A paused session only runs again with its next prompt, and its resume restarts the stopped successor (05-runner.md section 3.3 step 4) and restores the session there from its checkpoint (`place` `golden`, `moved: golden`), as before.
   A recorded successor of an earlier attempt is reused as it is: a running one is stopped when no session lives on it, a stopped one is not started.
   A running successor on which a resume is held (`room.held_resumes`) is not stopped either.
3. The same path serves the automatic switch, a request by hand (`vm_switch`) and `agent-runner vm replace`.
4. **The rebuild of a lost VM** (addendum HOT-38) makes no VM when no session of the lost VM waits to continue (`vm.rebuild_unneeded`); a rebuild for sessions that wait is unchanged.
5. A session start that replaces a stopped outdated VM (05-runner.md section 3.3 step 4) is unchanged: that session needs the running VM.
6. No runner version: the hub gives the runner no new order, and the change acts with the next runner release, without a new golden.

### Consequences
- A switch never leaves more running VMs, or more memory and disk promised to running VMs, than it found.
- The first resume of a paused session after a switch waits for the boot of the stopped successor, as a resume on a stopped VM always does.
- Tests (`tests/platform/runner/vm/test_golden_switch_capacity.py`): outdated VMs without sessions (one stopped, one running) leave no running VM and no promised memory or disk behind, and a VM with paused sessions leaves a stopped successor that its session's resume restarts.

## Addendum PR-4761 (2026-12-31): the hub says whether a parent on another device rests

### Finding
On a device most stopped, outdated workgroup VMs were held by `subagent` alone, and each of them kept a retired golden on the disk.
Their children were `suspended`, and their parents had no session row on the device: since [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) section 7 a child may run on another device than its parent.
The addendum PR-540 judges a child by its parent's row, so `judge` never took such a child for a resting one, and `Turns._rests` kept it.
Nothing but the end of the task ended that hold.
A second gap kept rows for longer: the health probe reads running VMs only, so a stopped VM whose Lima instance was deleted by hand stayed in the store, with its golden, until the next restart of the runner.

### Decision
1. **The hub decides, the device carries it out** (rule E-76).
   The device state names a `suspended` child with `parent_rests` while its parent and every ancestor rest (`agent_hub.operations.resting`).
   The device has no threshold and no age rule of its own for it.
2. **What rests.**
   An ancestor rests when it is `suspended`, `stopping`, `stopped` or `failed`, or when the hub has no such session any more.
   Above an ancestor that ends or ended nothing is asked, since everything below it ends with it.
3. **What keeps the child.**
   Each reason of the addendum PR-540 has its counterpart at the hub, and the hub adds two only it knows:

   | The device sees | The hub reads |
   |---|---|
   | a prompt waits to resume the parent | the pending prompts of a main session, an open routed instruction of a child |
   | a retryable model error, continued later | `retry_wait_until` |
   | a credit or model pause that cut a turn | the pause's reason and the transition before it |
   | nothing | the ancestor's device failed within a turn |
   | nothing | an instruction the ancestor gave is `accepted` or `executing` |

   The hub cannot read whether a pause cut a turn, so it takes one for a cut when the session was `working` before it, had ended its turn on a model error, or was `idle` for less than 60 seconds.
   A wrong guess there only keeps the child for longer.
   The same reasons keep the child when they are its own: a turn of the child that is continued later would be lost with it.
   They have no time limit, so a parent that is unknown never releases a VM by itself.
   The device reads its own store for them too (`kept_parents`), now also for the child itself.
4. **What the device still checks** right before the end (since the addendum PR-5102 also a running job): an instruction listed for the child or being handed over, its newest instruction's turn, the child's lock, a person's terminal, and every ancestor it knows itself.
   It reads the newest device state again for this, under the child's lock, not the one the switch judged by.
   A parent that resumes in between takes the word back with the next device state, and its instruction does so from its acceptance on, before it is routed.
   What is left is the time a device state needs to arrive: an instruction accepted in it finds the child ended and fails `not_found`, and the parent still reads the last result.
   So the parent learns it, and no instruction is lost silently.
5. **The end is the one of the addendum PR-540** (`Turns.release`), with nothing new for the parent to handle.
   The hub lists the child `stopped` to the parent's device, which sends the parent a `subagent.finished` notice of its own for this end, without waking it.
   That device cannot tell this end from another end of a `suspended` child its parent did not ask for, so each of them gets such a notice.
   `get_subagent_result` answers `stopped` with the last result, and a later instruction is refused `not_found`.
   After a restart of the parent's runner between the end and its notice, the notice still has an ID of its own once the notice of the last turn is stored for the parent; only when that one was never stored does it repeat the ID of the last turn's.
   The ID an end is first told with is kept in the child's row (`remote_child.end_ping`) and repeated by every later notice of that end, and a stop the parent asked for (`remote_child.stop_asked`) is never told as a release; the result reads the same.
   Whether the end was told as a release is kept with that ID (`remote_child.end_release`), and a later notice sends both as kept, also when an instruction was marked as handed over since.
   The notice the hub listed for the end of the last turn counts as the stored notice of that turn.
6. **The bound.**
   The hold ends with the next device state after the hub's decision (30 s) plus one pass of task `vm-pool` (60 s).
   The clean-up removes the golden once two of its passes (10 min apart) found it unused.
   A device that cannot reach the hub acts on the hub's last word: an instruction given meanwhile then fails `not_found` as in point 4.
7. **Missing instances.**
   Task `vm-pool` compares its stopped workgroup VMs with one listing of Lima per pass and treats a missing one as the addendum HOT-38 does (`VmManager.missing_pass`).
   A listing that failed, or that names no instance of any VM or golden the store knows, deletes nothing.
   A VM somebody works on waits for the next pass.
   A VM set aside after a failed restart is treated alike, because without its instance there is nothing left to analyse.
8. `workspace_incomplete` holds as before: work that git does not hold is never deleted by itself.

### Consequences
- An older runner reads past the field, and an older hub sends none: the child then holds its VM as before.
  So `parent_rests` alone lets the hub and the runners be released in either order.
  The storage notice of the same pull request asks for the hub first (`contracts/changes/STORAGE-NOTICE.md`): a newer runner beside an older hub reports `decision_missing` for `vm_held_warn_s` once.
- For a device with a suspended child the device state decides `parent_rests` in one statement for all of them, by primary keys and partial indexes.
  It also reads the pending prompts of the `suspended` main sessions among their ancestors that the device does not run, when there are any.
  A device without a suspended child runs none of this.
- The conversation and the workspace of such a child are lost with its VM, as the addendum PR-540 accepts.
- Tests: `tests/platform/hub/operations/test_parent_rests.py` (the hub's decision with every reason), `tests/platform/runner/subagents/test_vm_release.py` and `test_remote.py` (the end, what the parent learns, and one pass that retires the VM and its golden), `tests/platform/runner/vm/test_golden_switch.py` and `test_vm_replace.py` (the switch and the missing instances).

## Addendum PR-5102 (2027-01-01): a running job keeps a resting child

### Finding
The end of a session deletes its session work VM, and the task work VM when no other session of the task is active.
A `suspended` child can still have a job running there, and neither the hub nor the device asked for one, so the move of its workgroup VM could end that job.
The notice of the end had a gap as well: the parent's device reads the hub's list in snapshots, and when it saw the child `idle` and then `stopped`, the notice repeated the ID of the last turn's and was dropped.

### Decision
The code of points 1 to 4 came with #5080; this addendum records it.

1. **The hub** does not name a child with `parent_rests` while `hub.child_jobs` has an open run of it, which its device reported (ADR-631 section 5).
2. **The device** keeps the child, whatever the hub says, while a job the child started runs, or any job runs in a work VM its end would delete (`Turns._ends_with`, `WorkVms.ending_with`).
   It asks in `rests` and again in `_release`, under the child's lock and directly before the end.
   No answer within 5 s and an unreadable answer count as a running job.
   The next pass of task `vm-pool` tries again, so the child is ended once the job has ended.
   The rule holds for every resting child, also for one whose parent runs on the same device.
   The sessions below the child count with it, because its end ends them: a job of one of them, or in a work VM of one, keeps the child (`subagents.store.below`).
   Another session of the task that is `stopping` does not keep the task VM: it may end before the child's teardown, which then deletes that VM.
   Which work VMs would go is read again once they answered, and one that came in meanwhile is asked before the end.
3. **Why both ask:** a device reports jobs only for a child whose parent runs elsewhere, and the report can be older than the job.
4. **The notice of the end** has an ID of its own also when the parent's device never saw the child `suspended`: it is enough that this device sent the notice of the child's last turn and that no `subagent.stop` of the parent asked for the end.
   An end before the notice of the last turn keeps that turn's ID and wakes the parent, as before.
5. The runner raise is `PR-5102` (kind `rule`): an older runner does not ask for a job before it ends the child.

### Consequences
- A job that never ends keeps the VM of its child and that VM's golden until the job, its work VM or the task ends.
- Tests: `tests/platform/hub/operations/test_parent_rests.py`, `tests/platform/runner/subagents/test_vm_release.py` and `test_remote.py`, and for what changes after the listing of point 7 of the addendum PR-4761 `tests/platform/runner/vm/test_vm_replace.py`.

## Addendum PR-5503 (2027-01-02): a job that starts, and a job below the child on any device

### Finding
The addendum PR-5102 left three gaps.

- A job whose start was under way while the device looked was in no list yet, and a work VM that had answered once was not asked again.
- Another session of the task could stay when the device looked and end while the child was being stopped.
  The child was then the last session, and its teardown deleted the task VM although nobody had asked it for a job.
- The device knows only the sessions it runs itself.
  A job of a session below the child on another device did not keep the child, although its end ends that session too.

### Decision
1. **The last look comes after the last wait.**
   `WorkVms.under_way` names the jobs of this daemon, the calls that may start one (counted before their first wait) and the starts and requests in flight, for the child, the sessions below it and the work VMs that would go.
   The end begins in the same step.
2. **No job starts for a session whose end for the move has begun** (`WorkVms.end_begins`): such a call gets the tool error `unavailable`.
   When the child does not end after all, its sessions may start jobs again.
3. **After such an end the task VM stays while a job runs in it.**
   Its teardown asks the VM once more, and `runner.workvm.delete_reason` keeps `session_ended` on the live row, also over a restart of the daemon.
   The slot pass deletes the VM once no job runs in it, and a new session of the task takes the mark away.
   The close of the task deletes it at once, as before.
4. **The hub says whether a job runs below a `suspended` child:** `jobs_below` of the device state (`agent_hub.operations.resting.jobs_below`).
   It follows the sessions down over every device and ends at one that ends or ended, since everything below that one ends with it.
   It does not name such a child with `parent_rests`, so an older runner keeps it as well when the parent runs on another device.
5. **The device of a child placed for a parent on another device reports `jobs` also for a job of a session below it there.**
   The hub gets no other report of such a job.
   It then also keeps the parent's task on its device (ADR-631 section 2).
6. All work VMs are asked at once, and the 5 s hold for all of them together.
7. The runner raise is `PR-5503` (kind `rule`).

### Consequences
- The hub's word is as old as the newest device state: a job that starts on another device after it is not seen, as for `parent_rests`.
- The two reads of a device with a suspended child go out in the pipeline of its other reads, by `session_parent` and `child_jobs_running`; no index and no migration is new.
- Tests: `tests/platform/runner/subagents/test_vm_release.py` and `test_remote.py`, `tests/platform/runner/workvm/test_slots.py`, `tests/platform/hub/operations/test_parent_rests.py` and `test_remote_children_timing.py`.

## Addendum PR-5608 (2027-01-02): the hold for a job over a restart and at the edges of an end

### Finding
The addendum PR-5503 left four gaps.

- The end of a session left the daemon's memory only with its teardown, which the guest's report starts.
  A child stopped without its guest stayed in it until the next restart, and every later end in its task waited for jobs.
- A device reported only the jobs its own daemon had started.
  After a restart it reported a job that still ran as ended, and the hub no longer named it to the devices above.
- The slot pass took the mark of a VM held for its job away after it had seen a live session.
  That session could be `stopping`, and its teardown could set the mark in between, so the next pass deleted the VM with the job.
- When the child's row could not be read after its stop, the sessions below it could start jobs again although the child was ending.

### Decision
1. **The slot pass forgets a session whose row is final or gone** (`WorkVms._forget_ended`).
   It does so after its look at the VMs, and only when every VM of the task is gone, is marked or has a session that keeps it.
   A session that is ending does not keep the task VM: until it ended, the hold stays, so its teardown asks for a job as well.
   Its own session keeps a session VM until it ended.
2. **After a restart the device asks the work VMs for jobs of the daemon before** (`WorkVms.older_job`).
   It asks the session VMs of the placed child and of the sessions below it, and the VM of their task.
   Until a VM answered, the device reports nothing, so what the hub lists stays.
   An unreadable answer counts as a running job, and the VM is asked again every 5 s until it runs no such job.
   A VM that runs no more is forgotten as well, also one of no placed child, which nobody asks.
   The questions run beside the tick, which waits for none of them, and end with the daemon's subagent loop.
3. **Only a session that stays takes the mark away** (`records.unmark`).
4. **Jobs may start again only once the child's row says that it stays.**
   When the row could not be read, the slot pass reads it (`WorkVms._settle_unsure`).
5. **Every decision that drops a hold, takes a mark away or lets a teardown delete a VM asks one shared read whether a session stays** (`records.staying`).
   It locks the row of the session that stays (`FOR SHARE`) and checks its state again under the lock, so an end under way is waited for and judged as it was committed.
   A mark and the hold of a task VM go while that lock is held; a session VM needs no lock (addendum PR-5764, decision 4).
   The answer that no session stays needs no lock, because an ending session only ends and an ended one never returns.
   The read never waits while it holds the lock of another session, so two ends cannot wait for each other.
   It serves the slot pass (`_needed`, `_forget_ended`, `_settle_unsure`, `records.unmark`), the teardown (`session_ended`), the look before an end (`ending_with`) and the read after it (`Turns._end`).
6. The runner raise is `PR-5608` (kind `rule`).

### Consequences
- A VM's job list names no session: after a restart a job of another session in the task VM counts for the placed child as well, until it ends.
  The child is kept longer than needed then, never shorter.
- After a read that failed, a child that stays can start no job until the next slot pass, at most about a minute.
- The measured device state has resting children with sessions below them and the ended jobs of a long history.
  The plan test refuses a scan of `hub.child_jobs`.
- Tests: `tests/platform/runner/subagents/test_vm_release.py` and `test_remote.py`, `tests/platform/runner/workvm/test_slots.py` and `test_records.py`, `tests/platform/hub/operations/test_remote_children_timing.py`.

## Addendum PR-5764 (2027-01-02): the work VMs keep the hold, and a long job list hides no job

### Finding
The addendum PR-5608 left these gaps.

- The hold of an end stood only in the daemon's memory until a deletion found the job and marked the VM.
  A restart between the stop of the child and that mark lost it, and the next teardown or slot pass deleted the VM without asking for a job.
- The job list of a work VM named the 50 newest jobs.
  A job that still ran was missing after 50 newer ones, so after a restart its VM counted as one without a job.
- A VM that ran no more left the memory of the device only while a placed child asked for it.
- The text said that every hold goes under the lock of a session that stays, which the code does not do for a session VM.

### Decision
1. **The hold is written on the work VMs before the child is stopped** (`WorkVms.end_marks`, `records.mark`).
   It is the mark a deletion already left: `delete_reason` `session_ended` on a row that is not being deleted.
   The live session VMs of the sessions that end and the VM of their task get it, here or on another device.
   When it cannot be written, nothing is stopped.
   The hub's word on a job below the child (`jobs_below`) is read again once it is written, directly before the stop: a job reported meanwhile keeps the child.
   The slot pass takes it off as before, but not while a session of the task ends for a move.
   Both write one after the other, so the pass never takes off the mark of an end that began after its look.
2. **The job list names every running job before the ended ones** (`workvm-job list`, helper version 12).
   It still holds 50 jobs at most, so an older runner reads it as well.
   A list full of running jobs may leave one out, and so may a full list of an older helper.
   After a restart both count as a job of the daemon before, until the VM says otherwise or runs no more (`WorkVms._runs_unknown`).
   Both count as a running job as well when the device asks before it ends a session, releases a task, lets an idle VM give way or deletes a VM only without a job (`WorkVms._busy`).
   The end after the idle time goes by the jobs the list names, here and on another device: a full list of an older helper stays full, and the VM would never end.
3. **Each tick of the subagents looks which VMs of the daemon before still run** while it knows one, also when no placed child is left or each has a job of its own (`Remote.report_jobs`).
4. **A session VM needs no lock when the hold of an ended session goes.**
   Only the answer that its own session ended keeps the hold, and that answer is final.
   A session that has not ended needs no hold of another one: when it ends for a move it has its own.
   Locking several sessions at once would break the rule that the read never waits while it holds the lock of another session.
5. **The wait for the lock of a session has no time limit of its own.**
   No row lock of the runner has one; only its migrations set `lock_timeout`.
   A change of a session's state holds the row for a few statements of one transaction, and the guest is called after its commit.
   A limit would add an outcome "not known" that every caller had to treat as "stays", without a case that needs it.
6. **A work VM on another device still ends with the session that requested it**, also while a hold stands and a job runs in it.
   The hub ends the placement then ([13-work-vm.md](../spec/13-work-vm.md)), and its decision stands (rule E-76), so the device that asked could not keep the job.
   The hold is for the end of a child, and a child never requests the VM of the task: it works in its own.
   Keeping such a VM would need a placement that belongs to the task instead of a session, which is a change of the hub's contract and not part of this addendum.
7. The runner raise is `PR-5764` (kind `rule`).

### Consequences
- After an end that did not begin, the mark stays on the VMs until the next slot pass.
  The ordinary end of the last session within that minute asks for a job first.
- A VM of an older work image with 50 jobs or more counts as running a job, until it is stopped for idleness or ends.
  Until then it holds a resting child and a move of its task, and it does not give way to another VM.
- The job helper reads the state of every job for a list, one small file per job.
- Tests: `tests/platform/runner/subagents/test_vm_release.py` and `test_remote.py`, `tests/platform/runner/workvm/test_slots.py` and `test_placed_source.py`, `tests/platform/images/test_workvm_job_end.py`.
- Like the earlier addenda on resting children it holds for the built state (addendum PR-5806).

## Addendum VM-STAND (2027-01-02): the hub shows what keeps a VM and a golden on a device

### Finding
A stopped VM with suspended sessions read `sessions: 0` in every answer of the hub.
That count is the one of the placement: it holds only the sessions that take a place on a VM (`agent_hub.scheduler.load.OCCUPYING`), and a suspended session takes none.
So a VM that could not be deleted because of its sessions looked like one nobody needed.
No answer named the golden images of a device either, so a retired one kept for a single VM was not visible outside the device.

### Decision
1. **`sessions` keeps its meaning, and a second count stands beside it** (`stand.sessions`, `agent_hub.vmswitch.stand`): every bound session that has not ended, per state.
   Changing `sessions` itself would have changed what the placement and the active work mean.
2. **One object `stand` in every answer that lists these VMs**: the golden, whether the VM is outdated, the sessions, the time of the stop, the written blocks of the disk and the holds per cause.
   The holds name no session, since a reader of a device may not read every workgroup on it.
3. **The hub derives the time of the stop** from the reports it gets (`hub.vm.stopped_at`).
   A VM stopped before the column came has none, and the hub invents none.
4. **The device reports its golden images** with the outbox item `goldens`, the whole set when it, a state or a size in GiB changes.
   It measures and reports only; the hub finds the VMs that keep each (rule E-76).
   A VM set aside after a failed restart (HOT-34) also keeps its golden, and a runner from before addendum PR-5895 reports neither `upgrade` nor a hold for it.
   It counts as outdated by its retired golden, and each golden says how many of its VMs are set aside (`set_aside_total`).
   A metric sample would have lost the set while the device is offline, and a heartbeat would have carried it unchanged every time.
5. **A change reaches the open overview by an event**: the report wakes the build of the stored answer, and its commit sends the frame `platform_fleet` (rule E-105).
   The poll of the page stays as the safety net.
6. Nothing is deleted or placed by any of these values.

### Consequences
- Fields, compatibility and rollout: `contracts/changes/VM-STAND.md`.
- Tests: `tests/platform/hub/vmswitch/test_stand.py`, `tests/platform/runner/vm/test_golden_report.py`, `web/tests/core/platform/vm-stand.test.ts`.

## Addendum PR-5806 (2027-01-02): once nothing rests, a switch carries nothing over

### Finding
This decision moves paused sessions to the new golden and names what holds a VM while a session on it cannot move.
Most of its rules exist because agents rest: the hold reason `subagent`, the holds for a checkpoint that is due, missing or incomplete, the new VM that is made ready for paused sessions, and the later addenda on a resting child of a resting parent.
Rule [E-109](../KONZEPT.md#e-109) ends that: an agent is ended when its job is done, and its conversation lies in an archive at the hub ([ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md)).

### Decision
This addendum records the target; the steps of ADR-5806 build it, and until then the text above describes the built state.

1. The sentence of section 1 that a VM is ready "when every session on it that is not `stopped` or `failed` is a main session in state `suspended` whose checkpoint is complete" is replaced for the target design.
   An outdated VM is ready once no live agent needs it, and it is then deleted after its uploads.
2. The hold reason `subagent` falls away with step 6, and the holds that name a paused session fall away with step 8.
   What still holds an outdated VM is a live agent, a running job or an upload the hub has not taken.
3. Nothing is carried over a switch: a successor starts from the archive at the hub on a VM of the current golden.
4. No new VM is made ready for sessions that might come back, and no VM is left stopped (step 10).

### Consequences
- The addenda PR-540, PR-4761, PR-5102, PR-5503 and PR-5608 on resting children hold for the built state and end with the steps that end the rest.
- A switch of the golden is bounded by the running work of a VM and no longer by sessions that rest on it.

## Addendum PR-5895 (2027-01-02): a stopped outdated VM keeps no disk in silence

### Finding
On a device of 228 GiB two stopped workgroup VMs, two and three goldens old, kept their disk for days, and with them the retired goldens they were cloned from.

1. The new VM was made before the old one was deleted (section 3).
   With room for only one of them the disk refused the new VM, and only the deletion of the old one could have ended that refusal.
   The switch and every session start repeated it without end.
2. A hold that lasted was named by `agent-runner doctor` and the storage notice of the hub (addendum PR-4761), but raised no alert.
3. The age of a `capacity` or `switch_failed` started again with every retry: the retry first reported `switching`, which names no hold, and that dropped the stored time.
   So neither the doctor nor the notice ever saw such a hold grow old.
4. A VM set aside after a failed restart (addendum HOT-34) is never visited by the switch, so its disk and its golden were kept without a cause in any of these reports.
5. A session start logged `vm.golden_replaced` before it tried, so each refused attempt left a pair of lines that read like a replacement and its failure.

### Decision
1. A refusal for the disk alone no longer keeps a VM whose sessions may all move.
   - The switch deletes the VM without a successor, as it does for a VM without paused sessions (addendum of 2026-12-22).
     No session waits at that moment, and a clone could still be refused, because the blocks the VM shares with its golden come back only with the golden.
   - A session start deletes the VM first and makes the new one in the freed room, because a session waits for it; the switch is recorded and reported as before.
   - The paused sessions keep their `vm_id` and continue from their checkpoints on the workgroup's next VM, the path of a lost instance (addendum HOT-38).
     After a switch without a successor the restore note names another VM of the device instead of the new version; what is restored is the same.
   - This changes the sentence that nothing is deleted before the new VM exists for this refusal only.
     The restart of the old VM needs the same room, so nothing that could have run is lost.
2. A VM that is stopped and outdated for longer than the hub's `decisions.vm_held_warn_s` (one day) is reported.
   The bound starts, stops and deletes nothing: the hub decides whether a VM exists (rule E-110, #5880), so the device gets no new rule that deletes a held VM and none that judges its sessions.
   Point 1 is no such rule: that VM may move already, and only the order of its deletion and the new VM was wrong.
   The figure exists already for `agent-runner doctor` and the storage notice; a second one on the device would break rule E-76.
   The time is kept per VM (`runner.outdated_since`), since the time of a cause starts again with every change of the cause.
3. What ends each hold, and what happens after the bound:

| Hold | What ends it | What the runner does | After the bound |
|---|---|---|---|
| `checkpoint_due`, `checkpoint_missing` | a fresh checkpoint | starts the VM for it, at most 3 times | reported |
| `workspace_incomplete` | work committed and pushed, or the session's end | nothing it could do | reported |
| `checkpoint_impossible` | a switch by hand, or a guest below the minimum | nothing it could do | reported |
| `session_active`, `subagent` | the session pauses, rests or ends | pauses idle sessions, ends resting children | reported |
| `capacity`, the disk | the VM's own deletion | deletes it at once | does not last that long |
| `capacity`, memory or turn | room on the device | tries again after the backoff | reported |
| `capacity` of a start for a checkpoint | room on the device | tries again in every pass | reported |
| `switch_failed` | a golden that starts, a Lima that answers | tries again after the backoff | reported |
| `set_aside` | the end of the analysis: the operator deletes the instance | never touches it | reported |

4. `capacity` and `switch_failed` keep their time while the switch tries again; it ends with the success or with another outcome.
5. A stopped outdated VM that was set aside reports the hold `set_aside`, its only one, so the doctor, the storage notice and the web client name it like any other.
   An older hub refuses a reason it does not know, so the runner sends it only to one with `vm_upgrade_version` 3 and otherwise reports it on the device alone.
6. Work that git does not hold is never deleted to meet the bound (addendum PR-4761 point 8).
7. A retired golden that is still there after the same time is reported with the VMs that keep it.
8. No step of the switch deletes a VM while its handling as unhealthy runs (`VmManager.handles_unhealthy`, addition of #5786): that handling still reports the sessions that ran in it.
   The pass leaves such a VM for the next one, and each deletion asks once more right before it, since the handling may begin while the switch holds the VM.
9. `vm.golden_replaced` is logged after the replacement, and the same refusal of a VM once until its reason changes.

### Consequences
- The report is one alert line per VM or golden, `runner.alert vm_outdated_held` and `runner.alert golden_retired_held`, and the metric `agent_runner_device_outdated_held{kind}` with the alert `agent-runner-outdated-held`.
- An older hub names no figure; until it does, point 1 works and nothing is overdue.
- A workgroup default or a task's choice that names a VM deleted without a successor is not moved to another VM, as with every VM deleted that way.
- Tests: `tests/platform/runner/vm/test_outdated.py`, `tests/platform/runner/vm/test_lifecycle.py`, `tests/platform/runner/test_store.py`.