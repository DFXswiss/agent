# 11 Work VM on request (ADR-059)

> A whole physical Mac instead of a VM: **dedicated Mac**, `docs/platform/spec/17-dedicated-mac.md` (ADR-325).
> It
> uses the tools of section 3 with `target: "mac"`, the job protocol of section 5, the records of section 8 and the
> billing of section 7; everything else is in that chapter.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the guests of the work, test and browser VMs get a boot key, and what this chapter lets the runner read or
> seal - the parameters and results of `workvm.*`, `test.run` and `browser.*` (commands, output, typed text, files,
> downloads, screenshots), the workspace mirror of `workvm_sync` with its manifest, and the logs of jobs and test
> runs sealed under `k_log` with their signed manifest (§12.3) - is sealed between the session's guest and the
> executing VM's guest, the logs by the central executor; the `browser.state` event and the frames of the live
> picture (§13.5, §13.6) are handed sealed by the browser VM's guest - the event is written by the party open
> decision D-538-3 names for the session's events, the frames are sealed under `k_frame` by the central executor;
> the runner carries ciphertext and keeps the
> metadata it needs to act on the VM.
> Until then this chapter describes today's state.
> The content of `mac.*` on a dedicated Mac
> is not part of P7 (ADR-538 §4a).

> Target of rule [E-92](../KONZEPT.md#e-92) ([ADR-1774](../adr/1774-every-vm-is-self-contained-and-placed-independently.md)): every work, test and
> browser VM is self-contained and placed by the hub on its own; when its device cannot admit it, the hub gives that
> VM alone to another eligible device, without moving its session.
> A test VM (`test.run`) is placed that way since ADR-1776 (§2 capacity, the kind `run`, and §12.2a) while the
> feature `placed_test_runs` is on; for it this ends the deviation of E-78 that ML-19 names.
> The switch's environments are in `src/agent_hub/features.json`; while it is off the test VM stays on the session's device and the
> deviation stays open.
> Where this chapter puts a work or browser VM on its session's device (§2 capacity, the mirror, §13.2), it describes
> today's state, an open gap of ADR-1774 section 5 and an open deviation of E-78, never a rule.
> The owner sharpened [E-78](../KONZEPT.md#e-78) point 6 on 2026-12-22: "es muss vollständig egal sein auf welchem
> gerät die vm läuft"; packages ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end the
> binding, with the workspace transfer of ADR-2020 D-2020-13.

> Rule [E-105](../KONZEPT.md#e-105): where this chapter describes an interval or a poll that carries an event the user sees, it describes the built state; that place is a defect against the rule, not the intended design.

Decision of the client of 2026-11-23 (ADR-059).
A session requests its own isolated Ubuntu VM through a platform
operation and may do anything inside it; the VM is tight towards everything but the internet and holds no
credential of the platform - the one exception, since ADR-904 stage S1c, are the vault items the owner released for that task (ADR-904 decision 3, ADR-101 section S1c: one task, at most 8 hours, in a tmpfs for the job that names them, masked in its output) (§3);
an SSH key of the vault never enters it, a job gets only an agent connection to the device that holds it (ADR-904 stage S1d, ADR-101 section S1d).
A further exception is the VM's own key of its guest link (ML-06): the VM creates it, the session (root in the VM) can read and copy it, and it speaks only for that VM's own health reports (section 7, KONZEPT A25 point 2).
This section is binding for the runner (`agent`), the guest, the work image, the contracts and the hub
and web (`agent-core`).
Stages: (a) request, commands, files, visibility in chat and terminal; (b) warm pool, start
time, lifetime, capacity, monitoring; (c) browser and web search; (d) web views, documentation, clean-up.

## 1. Terms
- **Work VM**: a Lima instance `<prefix>wvm-<8 hex>` of the **work image**, owned by one task (scope `task`) or one
  session (scope `session`).
  ID `workvm_id` = `wvm-<8 hex>` (random, independent of the Lima name).
- **Work account**: the macOS account that owns and runs every work VM (`AGENT_RUNNER_WORKVM_USER`).
  Its Lima home is
  `AGENT_RUNNER_WORKVM_LIMA_HOME`.
- **Job**: one command started with `workvm_exec`; ID `job_id` = `j-<12 hex>`.
- **Mirror**: `/workspace` in the VM, the copy of the session workspace (`work/` of the session).

## 2. Operations (03-api.md §9, ADR-012)

- Type: `workvm.request`
  - Params: `{cpus?, scope?: "task"|"session", command?, cwd?}` (`cpus`, when named, is 1 (`work_vm_cpus`): a work VM has exactly 1 core, 2 GiB RAM and 15 GiB disk (§12.0b, KONZEPT E-97); any other value is `vm_size_invalid` with the sentence `work_vm.message`; without either it or a declaration, 1 core, KONZEPT E-84 point 2)
  - Declaration: one of `command` above 1 core is refused naming its file and line while the hub caps the scope (`work_max_cpus` and `work_cap_scopes` of the device state, §12.0a)
  - Result: `{workvm_id, state, scope, cpus, memory_mib, disk_gib, created, ready_ms, resources?}`
  - Dedupe: none (idempotent: an existing VM of the scope that is large enough is returned with `created:false`)
- Type: `workvm.release`
  - Params: `{scope?: "task"|"session"}`
  - Result: `{released, workvm_id?, in_use?}`
  - Dedupe: none (idempotent: nothing to release is `released:false`)
- Type: `test.run` (KOR-43, §12)
  - Params: `{kind, command, cwd?, timeout_seconds?, cpus?}` (`cpus` is a size of a class table (`vm_cpus`), any other value is `vm_size_invalid`, naming the sizes; without either it or a declaration, 1 core, KONZEPT E-84 point 2)
  - Size: the test VM is no work VM of the one-core rule (§12.0b); it takes the larger of `cpus` and the declaration of `command`; a size the device's class does not offer is `vm_size_invalid`, one above the limit of the device `limit_exceeded`, and one that is not free now waits in the admission
  - Result: `{run_id, state, exit_code, duration_ms, ready_ms, summary, log, tail, reason, resources?}` (`resources` is absent only for a run an older runner began and this one ended after a restart, and for a guest before 0.25.0)
  - Dedupe: none at the hub; the runner joins a run of the same session on the same workspace while it runs (§12)
- Type: `browser.open` / `browser.close` (KOR-44, §13)
  - Params: `{url?, idle_seconds?}` / `{}`
  - Result: `{browser_id, created, state, workvm_id, ready_ms, idle_seconds, url, title}` / `{closed, browser_id, actions, reason}`
  - Dedupe: none (idempotent per session, §13.1)

> Rule [E-84](../KONZEPT.md#e-84) (2026-12-14) changed [E-79](../KONZEPT.md#e-79): a person chooses only the number of
> CPU cores, a size of the table of the device's class; RAM and disk follow from that row.
> What [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md) "What stays open" lists is an open deviation
> ([KONZEPT part D](../KONZEPT.md#d-offen)), and no permission.

- Sizes (rule E-84, ADR-1085, `agent_runner.vm_size`, the catalogue `contracts/vm/packages.json`): a VM has N CPU cores, N a size of the table of its device's class; RAM and disk follow from that row and are never chosen on their own.
  Class `M6`, sold to every organization: 1/2048 MiB/15 GiB, 2/4096/30, 4/8192/60, 8/16384/120 and 12 cores with all the VM memory of the device and 180 GiB (the runner gives the 12-core VM 24576 MiB today, ADR-1085 "What stays open").
  Class `M5`, the operator's own workspace devices (never sold, never charged, handed out several times over as before): 1/2048/15, 2/4096/30, 4/8192/60, 8/16384/120 and 16/49152/240 (15 GiB of disk per core as on `M6`, ADR-1085 addendum of 2026-12-19).
  The class is the device's, as the hub names it (the class of the chip of the device's hardware name, or the one a platform operator chose; 05-runner.md §1.3); a request names only cores - 12 cores only on M6, 16 only on M5 - and a declaration (§2.1) may name only the RAM and disk of that size in its device's table.
  This rule does not touch the session VM of a workgroup (`session_vm_cpus`), a CI VM (which keeps its cores) or history; a work VM is offered in one size only, the work-VM view `work_vm` of the catalogue: exactly 1 core, 2 GiB RAM and 15 GiB disk (§12.0b, [KONZEPT E-97](../KONZEPT.md#e-97), owner decision of 2026-12-22).
  No text, schema, example or error message offers a larger work VM: the inputs `cpus` of `workvm.request`, `workvm_exec` and `workvm_browse` take only 1 (`common.json#/$defs/work_vm_cpus`), and a refused work VM size names the sentence `work_vm.message`.
  The hub's cap enforces it at run time for every request and declaration (§12.0a, §12.0b).
  The size names `standard`, `large` and `xlarge` are no input any more; stored rows and events keep them, readers still show them.
  Every invalid size of a work VM is `vm_size_invalid` at once, whose message starts with the sentence `work_vm.message` (`vm_size.work_message`, never the sizes of a class) and ends with one reason.
  An invalid size of a CI VM or of the test VM of a `test.run` starts with the fixed sentence of `vm_size.SENTENCE` instead.
  The reasons: `cores missing` for a declaration without cores or while the hub names no default, `cores not offered: <v>`, `RAM <v> does not follow from the cores`, `disk <v> does not follow from the cores`, `size names are gone: <name>`.
  More cores than the hub's limit of the device (`decisions.workvm.max_size`, 1-16, 8 by default; ADR-820) is `limit_exceeded` of `workvm.request` and `test.run` and `params_invalid` of `workvm_exec` and `workvm_browse`, checked before the hub's cap (§2.1); without the hub's value the start fails visibly (`decision_missing workvm.max_size`).
  For the test VM of a `test.run` and the VM of a CI check that limit counts only where a person set it for this one device (`decisions.workvm.max_size_by_person`); otherwise the largest size the device physically has bounds it (ADR-2054, corrections of 2026-12-24 and 2026-12-28).
  The cores a job needs may come from the script itself (§2.1, ADR-390): a declaration of `command` may name 1 core (`agent-resources: cpus=1`), and one above 1 core is refused naming its file, line and the rule while the hub caps the request's scope (§12.0a, §12.0b); neither `cpus` nor a declaration gets the default of 1 core (below).
  Default = 1 core when no size is given ([KONZEPT E-84](../KONZEPT.md#e-84) point 2, owner decision of 2026-12-15; [ADR-1085 addendum](../adr/1085-vm-sizes-are-cpu-packages.md#addendum-2026-12-15-sessions-of-an-older-guest)): a `workvm.request`, a `test.run` or an implicit start that names neither `cpus` nor a declaration gets 1 core, for every guest.
  The hub names it in the device state (`default_cpus`) and the runner applies it; it never replaces a VM the scope already has, and without the hub's value the start fails visibly.
  A guest whose golden lacks the contract change `ADR-1085-vm-cpus` gets `vm_size_invalid` as `params_invalid` with the same message, the code its contracts know, so a refusal reaches it at once; its size names are refused like every size name.
  A session whose VM or golden the runner does not know counts as such an older guest.
  An existing VM of the scope that is smaller is replaced (`workvm.state` `deleted`, reason `resized`), unless a call
  or a job is in progress in it (`limit_exceeded`, retryable, with the sentence of §2.1); a larger one is returned
  as it is.
  A VM never shrinks.
  Its disk never shrinks either, because Lima can grow the disk of a clone but cannot shrink it (2026-12-15, every start on class M5 had failed with "shrinking the disk (50GiB --> 25GiB) is not supported").
  So the clone base of each slot has the smallest disk of the device class's table (15 GiB on both classes since the ADR-1085 addendum of 2026-12-19; `service.Bases.disk_gib`, from `contracts/vm/packages.json`), and every clone grows it to exactly the disk of its cores.
  A base is never smaller than the exported disk of its image, because Lima creates no disk smaller than its source image; `images/workvm.yaml` builds the image with 15 GiB (ADR-1085 addendum of 2026-12-19), so a base holds 15 GiB; an image built before with 50 GiB keeps its bases at 50 GiB until the device builds the new one.
  That a VM then holds a larger disk than its row is the owner's decision of 2026-12-15: „eine bestehende Platte nie verkleinern (Grösse = max(vorhandene, verlangte))“.
  With the 15 GiB image the bases follow the class minimum, so every clone gets exactly the disk of its row.
  The runner writes the template of a base for its creation and removes it afterwards, and it deletes and creates again a base whose disk is larger than that (`runner.workvm.base.replaced`): the start that asks holds the slot, so no other clone from that base is in flight.
  A clone gets the larger of the disk of its cores and its base's disk (`WorkVms._clone_gib`): the disk checks reserve that disk before the clone, and the row records it (`disk_gib`).
  If a base is larger still (its deletion failed, or the image instance in self mode), the clone keeps that base's disk, which the runner reads from Lima before every clone and records (`WorkVms._clone_disk`, `runner.workvm clone_disk`).
- Scope `task` (default for the main session): the VM of the task.
  Scope `session`: a VM of the requesting session
  only; a subagent always gets scope `session` (its request's `scope` is ignored), because a VM's `/workspace`
  mirrors one workspace.
  Commands of a main session use its own `session` VM when it has one, else the task VM;
  commands of a subagent use only its own VM.
- No fixed number of VMs per task, task owner or organization (ADR-075 addendum 2; the former
  `WORKVM_MAX_PER_TASK`, `WORKVM_MAX_PER_OWNER` and `WORKVM_MAX_PER_ORG` are ignored): the device's free resources
  decide (§7).
  Unchanged: the cores of one VM at most (`decisions.workvm.max_size`; for a test VM and a CI VM what the device physically has) and the time limits of one request.
- Device without the work boundary (§6) or without a ready work image: `workvm_unavailable` (new code,
  `retryable:false`).
  Once the runner's connection announced `work.placed` (ML-18, every runner since contracts/changes/ML-18-ANNOUNCED.md) it asks the hub first, also while the volume of the slot homes is away: its polls name the reason as `unready`, and the hub places the start on another device (`WorkVms._elsewhere`, contracts/changes/ML-18-UNREADY-DEVICE.md).
  A device that becomes unready only between that look and the check of the start asks the hub as well before it refuses.
  A hub that does not answer such a start and placed nothing for it holds it for at most 4 s, whether it cannot be reached or takes the request and stays silent: a poll ends then, and the device names its own reason.
  The device does not wait longer for the answer to the close of the ticket either; a ticket whose close never arrives holds nothing at the hub once its lease lapsed (30 s, with a placement 90 s).
  When no other device gives it a VM, the device's own checks answer: the session gets the true reason, with the code and message above, or a start here by a new ticket if the device can start again.
  This holds for `closed`, also after a placement that never started, for `impossible`, for a wait the hub or the queue's time ends, and for a grant to this device.
  The time already waited for another device comes on top of the time of these checks and of that new ticket.
  While the hub has not taken the end of a placement that never started, a device that can start again refuses the start here, retryable, and says that the earlier VM has not ended yet.
  A cancelled start, a start withdrawn for a move and one whose VM was given up meanwhile end as such, without those checks.
  A VM that started on the other device and was lost before this device learned of it ends the start retryable (`The central VM request ended.`), because the reason lies there.
  A login VM, a CI VM and a VM the hub placed on this device never ask.
  The credit, the size and the device's largest size are checked before the hub is asked (`check_request`).
- Capacity (§7, WORK-START).
  The hub orders cold work and CI requests globally by ticket sequence (`POST /v1/device/work-start`, 03-api.md §6.1).
  The authenticated session identifies the caller.
  A waiting ticket has no target.
  While an older request of the same device is due, a younger one leaves the device's next local grant to it but is still judged for a move, and it is judged again after every retry interval; requests that wait on another device never hold it back.
  A device that reports its measured disk (`disk_container_free_mib`, DISK-MEASURED) and its free RAM (`memory_free_mib`) holds several open grants at once, each within its room (ML-15 of runner-host-inventory.md, `starts.several`).
  A further start there needs its disk to fit now with every grant counted and its reported RAM to cover it and everything booked there, the RAM of the live image builds placed there that its report does not show yet included (`room.covers`, as every room); else it waits with the reason `disk` or `busy`.
  A device without those figures holds one open grant at a time, since the hub could not count several grants against its disk.
  A move weighs the bookings of at most four targets (`starts.WEIGHED`), the least occupied first among those with room by their reported RAM; when none of them has room after its bookings, the start stays on the caller's device.
  Polls keep waiting tickets alive for thirty seconds, and every answer renews the lease.
  A judgement takes the placement lock alone, never the global audit lock.
  No poll judges its ticket or waits for its judgement (ML-19); only a first poll may wait for the session's row, at most 50 ms (`occupancy.TRY_WAIT_MS`).
  The ticket is judged right after the answer, which names in `poll_after_ms` how soon the runner asks again (`agent_hub.capacity.later`).
  A first poll that cannot even write its ticket leaves none, and only the runner's next poll opens it: a start given up meanwhile is never placed.
  The disk decides like the RAM (WORK-DISK): a start whose disk does not fit the caller's device now gets no grant there, holds neither its grant nor its turn, and is weighed for a move to a device where it fits now.
  A start that no device the session may use can ever hold ends at once with `impossible` and a message that names the disk; a wait for the disk or for a move ends after 300 s with `impossible` and the reason `wait` (`starts.BACKSTOP`).
  Those 300 s count from the first judgement that named the disk or a move: the time before it, in which the start waited for memory or its turn or was not judged at all, does not count (`starts.counted`), and the message names the time counted.
  The time a release request holds the caller's device closed does not count for that bound nor for the runner's own queue deadline (`starts._rollout`, at most 60 minutes of the pause, [ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)).
  While neither ML-19 (`placed_test_runs`) nor ML-18 (`work_vm_anywhere`, for a device that announced `work.placed`) is on, a test VM is bound to the device of its session: the message of a disk wait names that device and says when another device had room (`starts.waited`).
  It names the disk the start is weighed with there (`disk.weighed_mib`): at most the 16 GiB a start is charged (ADR-2928), so it does not advise fewer cores, which would hardly help.
  Where the device can never hold the VM, or its runner reports only the room of a runner before DISK-MEASURED.md, that is the whole disk of the clone: the disk of the size, at least the clone base.
  There it advises fewer cores when the size needs more than 16 GiB and more than the clone base, and for a size the device can never hold it names the most the device gives one VM.
  A refusal without a judgement of its own (`later.GRACE`) takes the figures the device reported last.
  A waiting start of the kind `work` ends once its session stops, stopped or failed or its task is closed (`starts.over`).
  No other state of the session ends or refuses it: a device asks only for a session it runs, and the hub may learn much later that the session started, resumed or was suspended.
  After a `busy` answer to the session's release the hub asks no new release for 60 s (`starts.BUSY_HOLD`).
  Where only the disk of the device's ready agent pool VMs lets the start fit and no device with headroom takes it, the hub grants it with the order to give that disk back (`grant_yield`); the runner claims only unassigned pool VMs, inside its admission lock together with the work VM's row.
  A device whose disk holds not even the smallest work VM is strained for a new session, so a new session goes to a device with work storage while there is one (`STRAIN_DISK`).
  The device monitoring (`GET /v1/platform/fleet`, `work_starts`) counts the live waiting tickets of each device with the age of the oldest and their reasons.
  The eligible devices are ordered as ADR-1452 orders a placement: the smallest occupancy first, the fresh load score only between equal devices.
  A remote choice requires a safe session release (ADR-631).
  When no other device is better or no release is possible, the caller's own device gets the grant even while it reports no free RAM, because the runner can free room at the start (idle VMs give way, ADR-364); this holds for the first open grant of the device, a further one needs its room as above.
  A grant permits one immediate physical check, and a refusal returns the request to the hub.
  Cancellation and boot completion close the ticket.
  A lost runner leaves a bounded lease.
  A hub that does not answer one poll costs only that poll: the runner keeps polling the same ticket until `decisions.queue.workvm_s`, then answers `timeout` (`retryable:true`).
  A CI check is judged only on its controller device: online, the offered size, no other open grant there (or room beside the open ones, as above) and its room.
  The kind `run` exists only while the feature switch `placed_test_runs` is on (its environments in `src/agent_hub/features.json`; off, a start of the kind `run` is `request_invalid` and the runner runs its test run on the session's device as before).
  A test run (`test.run`, the kind `run`, ADR-1776) is never granted on its caller and needs no session release: the hub places its VM alone on the least loaded eligible device whose class holds the command's declaration, the session's own device judged by the same path, and answers `placed` with the attempt.
  While no device may take it, the run waits with the reason `ineligible` (bounded by `starts.BACKSTOP`) or `refused` (a device held back for 60 s after it refused or lost the run, not bounded by the backstop); the sentences above on the caller's own grant and the session release are about work and CI requests.
  Commands and workspace data stay on runners.
  Login and local disk resumes can only try immediately on the owning device.
  Central image builds already carry a hub placement.
  Their runner checks physical capacity once and reports a refusal through the build protocol.
  A PR check with an archive on its controller waits centrally for that controller.
  The hub checks the active workgroup assignment and pull-request link for a controller outside the session's device.
- `workvm.release` deletes the VM (`limactl delete -f`), its jobs and its mirror.
  A subagent's release reaches only
  its own `session` VM, whatever `scope` it names (it never works in the task VM).
  The task VM stays while another
  session holds it - a job of another live session, a tool call in progress, or, while another live main session of
  the task exists, any start of the VM in flight, whichever session of the task triggered it - the releasing one too
  (an implicit start, and a call waiting for it until the call is counted; an explicit `workvm.request` of the VM's
  scope that obtains a new VM, from before its turn in the capacity queue until it answered, a VM from the warm pool
  included; or the resume of the stopped VM until its caller has it), a job the runner did not start (one from before
  its restart) or a job list it cannot read; checked under the VM's lock - and the answer is
  `{released: false, workvm_id, in_use: true}` (log `runner.workvm release_refused ...
  cause=in_use holders=<n>`); a guest without the change `WORKVM-RELEASE-IN-USE` gets it without `in_use`.
  A job still
  running when its VM is deleted or stopped ends `lost`; its `workvm_output` / `workvm_kill` answer `not_found` naming
  the VM, the reason and, for a release, the releasing session (log `runner.workvm job_lost job_id= workvm_id= action=
  reason= [by=]`).
- Audit: the operation record itself (`op.registered`, transitions) – request, release; the runner adds the hub
  transition reason `workvm.deleted` when it deletes a VM on its own (task closed, orphan).

### 2.1 The size comes from the script (ADR-390)

A script states in its own code how many CPUs and how much memory (and optionally disk) it needs; the runner reads
that **before** it chooses or obtains the VM (`agent_runner.workvm.resources`).

**Format** – one line, the same in every language:

```text
agent-resources: cpus=1 memory=2GiB disk=15GiB
```

- Where: a script file (shell, Python, JS/TS, Ruby, …; also `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`)
  - How: a comment line in the first 20 lines: comment marker (`#`, `//`, `--`, `;`, `%`, `/*`, `*`, `<!--`, `'`, `rem`), then `agent-resources:`; a closing `*/` or `-->` is allowed; a shebang may come first
- Where: `package.json`
  - How: top-level key `"agent-resources": {"<script name>": "cpus=1"}` next to `"scripts"`
- Where: Makefile
  - How: a comment line in the comment block directly above the target's rule line (a recipe line, which starts with a tab, is shell and no part of it); a declaration in the first 20 lines that is not directly above a rule (a `.PHONY` line does not count as one) applies to every target without its own

`cpus` is required and, since a work VM has exactly 1 core (§2, §12.0b), `cpus=1`: a declaration above 1 core is refused naming the rule while the hub caps the request's scope (§12.0a); `memory` (`<n>MiB` or `<n>GiB`) is optional and exactly the RAM of that row; `disk` (`<n>GiB`) is optional and exactly the disk of that row (§2);
every key at most once, nothing else.
**Strict**: a line that starts like a declaration but does not follow the
format (also a missing colon, `agent-resources=` or another casing such as `Agent-Resources:`), two declarations in
one header or comment block (a UTF-8 byte-order mark before line 1 is no part of it), or a `package.json` entry that is not
such a text is an error naming the file and the line (`workvm_exec`: tool error `params_invalid`; `workvm.request`,
`test.run`: `params_invalid`).
It is never ignored.

Examples:

```bash
#!/usr/bin/env bash
# agent-resources: cpus=1
set -euo pipefail
npx jest --coverage
```

```python
# agent-resources: cpus=1 memory=2GiB disk=15GiB
import pytest
```

```makefile
# agent-resources: cpus=1
test-all:
	pytest
```

```json
{"scripts": {"test": "vitest run"}, "agent-resources": {"test": "cpus=1"}}
```

**Which file** – the command is split like the shell splits it (quotes, lines, `;`, `&&`, `||`, `|`, `&`, also written
together as in `(…)>log`, sub-shells, redirections; a command substitution `$(…)` or process substitution `<(…)` is
resolved on its own and stays a word of the command around it; a quoted operator or `#` is text; a line continuation joins lines, a `#` that starts a word outside quotes
begins a comment to the line end, the lines of a here-document `<<EOF` … `EOF` are text); `cd`, `cd -`, `pushd` and `popd` move the working directory (inside a
sub-shell until it closes; a brace group `{ …; }` and the words of `if`/`while` keep it; an absolute path inside
`/workspace` needs no known directory); prefixes are skipped (`VAR=value`,
`sudo`, `env`, `time`, `nice`, `nohup`, `exec`, `command`, `timeout`, `uv`/`poetry`/`pipenv`/`pdm run`, `npx`).
Per
simple command:

- Command: `bash|sh|zsh|dash|ksh FILE`, `python FILE`, `node|tsx|ts-node|bun|deno run|ruby|perl|php|Rscript|lua|pwsh FILE`, a path (`./ci.sh`)
  - Declaration read: the header of FILE (a shell's FILE needs a file extension or a `/`, an interpreter's a file extension: `python app` and `node ./server` name a directory or a module); `bash -c TEXT` resolves TEXT; `bash -eo pipefail FILE` skips the option's name
- Command: `npm|yarn|pnpm [run] NAME` (`npm test`, `--prefix`, `-C`, `--dir`, `--cwd` before or after NAME, up to `--`; the value of `--loglevel`, `--registry`, `--network-timeout` and the like is no NAME)
  - Declaration read: the `agent-resources` entry of NAME in that `package.json`, else NAME's own command resolved the same way (at most 4 levels)
- Command: `make [TARGET…]` (`-C`, `-f`)
  - Declaration read: above each target's rule, else the file's own; no target: `.DEFAULT_GOAL`, else the first rule
- Command: `pytest`, `python -m pytest`
  - Declaration read: the header of the `-c`/`--config-file` file, else of the first of `pytest.ini`, `.pytest.ini`, `pyproject.toml` with `[tool.pytest.ini_options]`, `tox.ini` with `[pytest]`, `setup.cfg` with `[tool:pytest]` upwards from the common ancestor of the path arguments, as pytest finds it (`.`, or words with a `/`,
    `::` or `.py` whose last part is a directory or a `.py` file - a number, a file of another kind or a hidden file is an option's value; without such a word the bare names, `pytest tests`; a file stands for its directory, `path::test` for its path), else from the working directory; `--rootdir` does not choose the file

Anything else (a program on the PATH, inline code, a path outside `/workspace`, a `--workspace` of npm) has no
declaration.
Several declarations in one command need the largest value of each.
The files are read from the
session's workspace, not from the VM, through the guest's export of listed paths, each only up to 1 MiB
(`files/export {dir: ".", paths, head: 1048576}`; a guest before 0.25.0 refuses `head` and is asked again without it;
`test.run` reads its own export).
A file that exists only in the VM has no declaration.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the session's guest reads the declaration and hands the runner the declared size with its reason; the runner
> no longer reads the script or the command.
> Until then this section describes today's state.

**Format of the size** – `cpus` is required; `memory` is optional and, when given, exactly the RAM of that size (`memory=2GiB` with `cpus=1`); `disk` is optional and, when given, exactly the disk of that size (`disk=15GiB` with `cpus=1`).
The parser reads every size of a class's table, so a declaration above 1 core of a repository is judged and, while the hub caps the request's scope, refused by that cap naming the rule (§12.0a, §12.0b), never silently rounded.
The file is read before the device's class is applied, so the format accepts the RAM and disk of any class that offers the size, and the choice (below) checks them against the device's class.
Cores of no table, a declaration without `cpus`, and a RAM or disk that does not follow from the cores are `vm_size_invalid` of the operations naming the file and line; every other format error, and every refused size of a tool call (whose closed error list has no `vm_size_invalid`), is `params_invalid` with the same sentence.

**Choice** – a work VM has 1 core: recorded `declared` when a declaration named it (also when `cpus` names it too) and `requested` when only the request's or the call's `cpus` did; `not_declared` is history only.
A larger `cpus` is refused by the guest, never rounded (§12.0a); a larger declaration is refused, never rounded, while the hub caps the request's scope (`work_max_cpus` and `work_cap_scopes` of the device state, §12.0a, §12.0b).
With neither, a VM that must start gets the default of 1 core the hub names (`default_cpus`, KONZEPT E-84 point 2, §2).
The limit of the device (`decisions.workvm.max_size`, ADR-820) is reached by no work VM of 1 core, but it is checked first, for every declaration and every scope (`WorkVms.size_for` runs `resources.choose` before it reads the hub's cap).
Then, while the hub caps the request's scope, the cap refuses a declaration above 1 core that is within the limit; a scope the hub does not cap (every scope but `run` while the hub names no cap) is bounded by the limit alone.
The test VM of a `test.run` (scope `run`) is bounded by what the device physically has instead, and by the limit only where a person set it for this one device.
A declaration above the limit fails, also on a capped scope, with `params_invalid` of `workvm_exec` and `workvm_browse` and `limit_exceeded` of `workvm.request` and `test.run`, and the sentence of a size above the limit followed by the declaration: "This work VM size is above the limit of the device.
The resource declaration <path:line> (<values>) needs <cores> CPU / <RAM>, more than this device gives one work VM." followed by the sentence `work_vm.message`.
For a `test.run` both sentences say "test VM", and the second ends with the most cores the device gives one ("at most <n> CPU cores.").

- **Implicit start** (`workvm_exec` or `workvm_browse` without a VM): the VM starts with 1 core, whether the call names `cpus: 1`, a declaration of 1 core or neither (the hub's default; without the hub's default the call is the tool error `vm_size_invalid`).
  A call that names more is refused before any VM is used (§12.0a); a call joins an implicit start of the scope in flight.
  The starting answer of `workvm_browse` has no `resources`.
- **Existing VM too small**: a running or stopped VM of the call's scope that is smaller is replaced (deleted, reason
  `resized`; the next VM starts with the chosen size, in the scope of the replaced one, and its first job gets a full
  mirror of the workspace, also with `sync: none`).
  First the new VM must be allowed (credit, size limit, work image:
  `check_new`); otherwise nothing is deleted and the call fails with that reason.
  This holds also where the hub could place the new VM on another device: a VM and its files are never given up for a placement that may not come.
  Under the VM's lock it is checked
  first: while a call or a job is in progress in it, or while it is starting or being removed, it is kept as it was,
  never marked, and the call fails `unavailable` with the sentence of the declaration, "…a VM never shrinks or ends a
  running job.
  Let the job end or kill it, then call again"; then it is marked `deleting` (a call that begins now
  starts nothing in it) and a call that began meanwhile keeps it as well, as `stop` does.
  The replacement ends what
  is left in the VM besides jobs - background processes, services, containers and files only in the VM (the owner's
  decision of ADR-390: the size comes from the script automatically); the tool description tells agents to run the
  declaring script before they start such work.
- **No declaration**: the cores of the VM the job runs on (or that the request named), never silent: recorded and shown as "No resource declaration - 4 CPU / 8 GiB."

**Record** – every `workvm_exec` job and every `test.run` carries `resources` (`ops/objects.json#/$defs/
workvm_resources`): `declared` (`{cpus, memory_mib, disk_gib, sources: ["path:line"]}` or null), `cpus`, `reason`
(`declared`, `requested`, `enlarged` – a smaller VM was replaced; `not_declared` of older records), `message`.
A new record names no size name; `workvm.state` events carry `cpus`, `memory_mib` and `disk_gib`, `test.run` events `cpus`.
It is in the
tool result, the `workvm.run` / `test.run` event (the job view of the web) and the result of `workvm.request` with
`command`; the runner logs `runner.workvm sized` / `runner.testrun sized`.
The answer of a placed run that may have started before it was lost names the resources and the times of its row; when several runs may have started, it names none.
A guest before 0.25.0 gets results without
`resources` and cannot send `command` (`guest_features.RESOURCES`); a test run an older runner began has none either,
so the field is optional in the contract.

## 3. Tools in the session (03-api.md §8.1)

Five MCP tools of the `platform` server.
The guest forwards each call as journal record `workvm.call
{pending_id, tool, arguments}` (pending kind `workvm`), waits for the runner's answer up to the call's
`wait_seconds` + 5 s (at most 33 s, below the `/mcp` route limit) and returns it.
The runner answers every call within that time, counted from the moment it took the call, less 1 s for the answer's way (`workvm.journal.guest_waits`, `DELIVERY_S`).
A call whose work has not ended by then is answered with the tool error `timeout` and the advice of HOT-60 (`SLOW`); its work goes on, its own result is not sent, and its end is logged as `runner.workvm call_slow` with its seconds.
An answer the guest no longer takes because it gave up on the call (`404 not_found`) is late: it is logged once as `runner.workvm answer_late` and never sent again.
An answer the guest refuses (`400 request_invalid`) is replaced once by the tool error `unavailable`, and the refusal is logged with the guest's code and pointers (`runner.workvm answer_refused`); only a guest that could not be reached is asked again, at most 3 times.
They are not reads: no
`platform.read` event, no `read.session.*` audit; every call is visible in the chat as the `session.tool` event of the
transcript (input and result) and in the terminal (Claude Code's own rendering).

| Tool | Input | Output |
|---|---|---|
| `workvm_exec` | `{command, cwd?, env?, stdin?, timeout_seconds?, wait_seconds?, sync?, vault?, ssh_keys?}` | job, or `starting` |
| `workvm_output` | `{job_id, offset?, limit?, wait_seconds?}` | job |
| `workvm_kill` | `{job_id, signal?}` | job |
| `workvm_status` | `{}` | `{workvm, jobs}` |
| `workvm_sync` | `{direction, path?, run_id?}` | `{direction, path, files, bytes, deleted, skipped, missing?, missing_count?}` |
| `workvm_browse` | `{url, action?, selector?, text?, wait_ms?, path?}` | `{url, final_url, status, title, text, screenshot?, job_id}`, or `starting` |

- `workvm_browse` drives the preinstalled Chromium (Playwright) through the helper `/usr/local/bin/workvm-browse` in
  the VM: `action` `read` (default: open `url`, wait for load and `wait_ms`, return the visible text ≤ 32768
  characters), `screenshot` (full page PNG, brought into the workspace at `path`, default
  `.workvm/screenshots/<job_id>.png`, so the session can look at it with `Read`), `click` (`selector`, then read) and
  `fill` (`selector`, `text`, then read).
  `url` is http(s), ≤ 4096 characters; any address the VM can reach.
  Each call
  is a job (`kind: "browse"`) and kept like any run.
  For anything beyond these four actions the session writes its
  own Playwright script and runs it with `workvm_exec`.

- `command`: 1–65536 characters, run as `/bin/bash -lc <command>` as root, `HOME=/root`, working directory `cwd`
  (absolute, default `/workspace`), plus `env` (list of ≤ 64 `{name, value}`, names `^[A-Za-z_][A-Za-z0-9_]{0,127}$`,
  values ≤ 32768 characters).
  `stdin` (≤ 1 MiB text) is given to the command, else stdin is empty. stdout and stderr
  go interleaved into one output file (it grows on the VM's own disk).
- `timeout_seconds` 1–604800 (absent: no limit), `wait_seconds` 0–30 (default 30), `sync` `"to_vm"` (default) or
  `"none"`.
- `vault` (ADR-904 decision 3, stage S1c, [ADR-101](../adr/101-agent-vault.md) section S1c): 1–16 items `{item, name,
  as?}` of the agent vault that the owner released for this task (`agent-platform vault vm`): `as` `env` (default)
  puts the item's value (an `api_key`'s key, a `login`'s password, a `secure_note`'s text) into the variable `name`,
  `file` writes it into a file (0600, in the VM's tmpfs, removed when the command ends) whose path is in `name`.
  The
  names are distinct and none is also in `env` (`params_invalid`, before any VM is used); `target: "mac"` takes no
  item (`params_invalid`).
  Right before the job starts the VM's helper must place items (helper version 6, else
  `unavailable`) and the runner asks the hub for each item with the tool `work_env` or `vm_file` (`agent_runner.
  vaultuse.vm`); a refusal is the tool error `forbidden` (with the hub's reason and the owner's remedy), `not_found`,
  `params_invalid` (a NUL in an environment value; a kind that cannot be placed is the hub's refusal `kind`) or `unavailable` (the hub not
  reached), and nothing starts.
  Every value is masked in the job's output by the helper (§5), so `output`, the
  `workvm.run` records and the run's log never hold it.
  On a platform device the hub refuses the runner the item
  (rule E-62) until the central executor seals items to the VM's boot key (ADR-538 P7); on a device of an organization
  that device places it (ADR-538 section 6).
  In a VM on another device (§8) it places the item only when its own verified logs prove that device an own device of the same organization; else the call is `forbidden` before the hub is asked and nothing is opened (`WorkVms.credentials_allowed`, [ADR-101](../adr/101-agent-vault.md) section S1c).
  That is asked before the task volume of the VM is opened and the workspace is sent, and again right before the use.
- `ssh_keys` (ADR-904 decision 9, stage S1d, [ADR-101](../adr/101-agent-vault.md) section S1d): 1–4 distinct items of
  kind `ssh_key` under the same release (`agent-platform vault vm`).
  The command gets `SSH_AUTH_SOCK`, an agent socket
  in the VM's tmpfs whose requests the job helper relays to the device (§5); the device holds the keys in its memory
  and answers the agent protocol itself (`agent_runner.vaultuse.ssh`, `agent_runner.workvm.sshagent`) - no key enters
  the VM.
  `SSH_AUTH_SOCK` may not be named in `env` or `vault` and `target: "mac"` takes no key (`params_invalid`,
  before any VM is used).
  Right before the job starts the VM's helper must relay (helper version 7, else
  `unavailable`), the runner asks the hub for each key with the tool `ssh` (a refusal: `forbidden` with the hub's reason
  and the owner's remedy - `vm`, `kind`, `confirm` among them -, `not_found`, `params_invalid` for a key that is
  encrypted or of another type, `unavailable`), and the relay must answer ready (`unavailable` otherwise); nothing
  starts then.
  While the owner asks for a confirmation per session (the hub's answer `session_vm_only`), the keys are
  forwarded only into a work VM of scope `session` of the calling session; in a task VM the call is `forbidden`
  (`ssh.SESSION_VM`: request a VM with scope `session`) and nothing starts.
  Each answer of the hub says how long its
  decision holds (5 s); after that, before any message of an agent connection - new or open - is answered, the hub
  decides each key again, and a refused key is dropped for the rest of the job before it signs again; after the hub
  could not be reached, new connections and messages that need a fresh decision are closed without asking it until
  the hub's `Retry-After` has passed, else the transport backoff of the device's sync client (1 s doubling to 30 s); at most 64
  connections are open at once, a further one is closed at once; at most 8 jobs with SSH keys run at once in one VM, a
  further one is `unavailable` before the hub is asked.
  A key whose item names `hosts` signs only in a
  connection bound to one of those host keys; only an item without the field signs for any host, and a `hosts` field
  that names no host (only blank lines or comments) fails closed - the key is refused with its reason, nothing is
  forwarded and nothing runs.
  The socket ends with the job on every path; its audit says `ended` when
  the job ended and `stopped` when the VM or the device went.
  As for `vault`, on a platform device the hub refuses the runner the item (rule E-62), and a VM on another device gets a key only when that device is a proven own device of the same organization.
  While the agent connection is open, that is asked again each time before the hub is; it ends `refused` once it no longer holds.
- Job object: `{job_id, command (first 256 characters), state: "running"|"exited"|"killed"|"timed_out", exit_code
  (integer or null), output, output_start, output_bytes, duration_ms, synced?}`.
  `output` is UTF-8 (invalid bytes and
  NUL become U+FFFD) of at most 32768 bytes: for `workvm_exec` and `workvm_output` without `offset` the tail of the
  output, else the bytes from `offset` (at most `limit`, default 32768).
  `output_start` is the byte offset of the
  returned text, `output_bytes` the total so far.
- Background work: `wait_seconds: 0` returns at once; processes started in the background (`&`, `nohup`, `setsid`)
  survive the end of the job (`KillMode=process`); `systemctl` services are real services of the VM.
  They end with
  the VM: release, idle teardown, session end, and the replacement of a VM too small for a job's declaration (§2.1).
- `workvm_kill`: `signal` `TERM` (default), `INT`, `HUP` or `KILL` to every process of the job.
- `workvm_status`: `workvm` null or `{workvm_id, state, scope, size, cpus, memory_mib, disk_gib, created_at,
  last_used_at, started_at?, queue_position?}` and 50 jobs at most, every running one and the newest others, `{job_id, command, state, exit_code, started_at,
  duration_ms}`.
  While an implicit start of the session's scope is in flight (§7) the VM is reported `starting` - also
  before its row exists, then with the shape of the VM about to start (`created_at` = the moment the start began) -
  with `started_at` (the moment the start began) and `queue_position` (its place in the device's capacity queue, 1 at
  the head where it is cloned and booted; null while it does not wait there: formal checks, warm pool).
- `starting` (`workvm_exec`, `workvm_browse`; `mcp/objects.json#/$defs/output_workvm_starting`): `{workvm_id, state:
  "starting", started_at, queue_position, message}` - the implicit start goes on and nothing ran; the sentence tells
  the session to call again in a minute or to follow the start with `workvm_status`.
  It comes when the start did not
  end within the wait of the call: at most 15 s, and never longer than the guest waits for the call minus the runner's
  reserve for its answer (`workvm_exec`: `wait_seconds` + 5 s, at most 33 s, minus 3 s; `workvm_browse`: 33 s minus
  8 s).
  A guest before 0.11.0 does not know this answer (nor `started_at` and `queue_position`, which it does not get):
  it gets the tool error `unavailable` "The work VM is starting or being removed.
  Try again shortly.".
- The mirror of `workvm_exec` (`sync: to_vm`) is waited for within the same budget (HOT-60).
  When it takes longer, the
  call answers the tool error `unavailable` ("... the command was not started.
  Call workvm_exec again ...") and starts
  nothing; the mirror goes on.
  A repetition - the same command of the same session - joins it or takes its result
  (ended at most 120 s before) and runs on the workspace as it was at the first call; any other command gets a mirror
  of its own.
  A call the runner does not answer at all
  is the guest's `timeout`, whose sentence tells the session not to repeat at once but to look with `workvm_status`
  whether the command started.
- `workvm_sync`: `to_vm` mirrors the workspace (or `path` below it) into `/workspace`: changed files only (SHA-256
  manifest of the last mirror of this session), deletions applied, files the VM created and the workspace never had
  are kept (build outputs, `node_modules`).
  Only changed files cross the link from the session's VM to the runner
  (FIX-02): the export names the keys of the last mirror's files (`known`), and the guest sends their content only
  when it changed (a guest before 0.12.0 sends every file).
  The mirrors of one VM and session run one after the other,
  so a call the session stopped waiting for and its repetition never export the workspace twice at once; the archive
  checks and every file step - writing the export, reading the archive fed to the VM, removing the scratch files -
  run outside the runner's event loop, in the thread pool `agent_runner.bulkio`, which grows with the load (HOT-49, review of HOT-43).
  Each mirror logs `runner.workvm push` with the files, bytes, the bytes
  that crossed the link (`transferred`) and `export_ms`, `apply_ms`, `total_ms`.
  `from_vm` needs `path` (a directory of the workspace): the files of
  `/workspace/<path>` in the VM – without `.git` directories, git-ignored files (`.gitignore` rules, also without a
  repository), links, special files and the protected names of 05 §5.3 – are merged into the workspace's `path`:
  the runner exports the workspace's `path`, overlays the VM's files, applies deletions only for files the mirror had
  pushed and the VM removed, keeps every workspace file that was excluded on the VM side, re-packs one canonical tar
  on the host and imports it (`replace=true`).
  The answer counts added/changed (`files`), `deleted` and `skipped`.
  Limits of the guest import (512 MiB, 100 000 entries) apply.
  `from_run` needs `run_id` and `path` and uses no VM: the kept result files of that earlier `test.run` of the task come into the workspace (§12.2c, ADR-4574).
- **File modes** (HOT-62, both directions and `test.run`): git's mode of a file survives the mirror.
  The guest's export
  names each file's `mode` (`100755` when its owner execute bit is set, else `100644`); `to_vm` writes a file `0755` or
  `0644` accordingly, and a change of the execute bit alone is a change that is pushed (the mirror manifest marks an
  executable file with `+x` after its SHA-256).
  `from_vm`: the helper's `pack` names the files whose owner execute bit
  is set (`executable`, §5); the runner writes them `0700`, every other file `0600`, and the guest's import keeps that
  bit.
  A work image from before HOT-62 names no modes: then a VM file keeps the mode of the workspace file of the same
  path, whatever its content, and a VM file the workspace does not have is not executable.
  The duplicate key of
  `test.run` (§12) names each file's execute bit, so a run after a `chmod` never joins one on the old modes.
  A guest
  before `guest_features.FILE_MODES` names no modes and writes every imported file `0600`, as before.
- Errors (`tool_error`): no VM → `not_found` ("No work VM: request one with workvm.request."); VM starting or
  stopped → the call starts it and waits (counts against `wait_seconds`; still starting → `unavailable`, but
  `workvm_exec` and `workvm_browse` during an implicit start answer `starting`, above); a VM being removed, and
  `workvm_output`, `workvm_kill` and `workvm_sync` during an implicit start → `unavailable` ("The work VM is starting or
  being removed.
  Try again shortly."); a failed implicit start → `unavailable` ("No work VM could be obtained: ...")
  for every call that waited for it, else once for the next `workvm_exec` or `workvm_browse` of the scope (§7);
  unknown job → `not_found`; invalid input → `params_invalid`; runner without work VM support → `unavailable`.
- A stopped VM (idle) starts automatically on the next `workvm_exec`, `workvm_output` or `workvm_sync`.

## 4. Work image (`images/workvm.yaml`, `images/workvm/`)
- Lima template: `vmType: vz`, `arch: aarch64`, the pinned Ubuntu 24.04 cloud image of `images/versions.json`,
  `mounts: []`, `containerd {system:false,user:false}`, `ssh {overVsock: true, forwardAgent: false, forwardX11:
  false, loadDotSSHPubKeys: false}`, `portForwards: [{guestIP: "0.0.0.0", proto: any, ignore: true}, {guestIP:
  "127.0.0.1", proto: any, ignore: true}]`, no `param`, no credential.
- Provisioning (`images/workvm/provision.sh`, once at image build, guard `/var/lib/workvm-image.done`): sshd on vsock
  port 22 (`sshd-vsock.socket`), `build-essential git curl wget ca-certificates unzip zip jq python3 python3-venv
  python3-pip pipx docker.io docker-compose-v2 docker-buildx sqlite3 ripgrep fd-find tmux htop` (`docker-buildx` for the
  image builds of ADR-865), Node LTS from the pinned tarball,
  Playwright with Chromium and its system dependencies (stage c), the helper `/usr/local/sbin/workvm-job` (§5),
  `/workspace` (root 0755).
  Further pinned Node.js runtimes lie side by side in `/opt/node-v<version>` (today `node24`), never on `PATH`, and a job chooses one with `/usr/local/bin/workvm-node` (`images/README.md`, "Node.js runtimes").
  The CI toolchains are PostgreSQL 16 with contrib (no cluster, service disabled, the step fails closed on existing PostgreSQL data and never drops a cluster), the pinned Rust in `/opt/rust` and the hash-checked Python wheels in `/opt/workvm-python/wheels` (`images/README.md`, "CI toolchains").
  Nothing is restricted for root.
  No automatic package update (HOT-60): `apt-daily*` and
  `unattended-upgrades.service` masked, `APT::Periodic` 0, `unattended-upgrades` and `needrestart` removed (a
  `needrestart` the session installs leaves jobs, the control channel and the platform browser alone).
- Source tag (HOT-60): the first 12 hex digits of SHA-256 over the files the image is made of (`images/workvm.yaml`,
  `images/workvm/`, `images/no-auto-updates-check.sh`) and the pins of `images/versions.json` its provisioning reads
  (`workvm.image.source_tag`), carried in the image's name.
  When the newest `ready` image does not carry the tag of
  the runner's own sources, the daemon logs `runner.alert workvm_image_outdated` (at its start and once per image) and
  sets `agent_runner_workvm_image_outdated`, `doctor` warns (`workvm_image outdated`), `workvm image list` prints
  `runner.workvm.image.source ... state=outdated`, and the root maintenance builds a new image (like the golden) on a
  device with work VMs.
  The VMs keep using the old image until the new one is `ready`.
  After each build only the
  newest `ready` image stays (`workvm.image.retire_superseded`): every older one loses its instance, its exported disk
  and the template an earlier version kept beside it and becomes `retired`; one that cannot be removed stays `ready` until the next build.
  A start makes its base and clone once more, from the image that is ready now, only when all of this holds (`WorkVms._replaced`): they failed with an error of Lima or because their image is missing, another image is ready, and what the failed clone left could be deleted.
  Otherwise the start fails with the first error.
  A clone that succeeds is kept, also when its image was retired meanwhile.
  A start of the warm pool is not made again: its entry goes, and the next refill makes a new one.
  The
  daemon's orphan pass deletes each slot's clone base of a `retired` image, unless a live VM or pool entry still names
  that image.
  An exported image keeps no build instance: `workvm.image.drop_exported` deletes it once the image is registered.
  A slot has a clone base only while it has a VM: the base is made from the exported disk before the clone and deleted with the slot's last VM or pool entry (`WorkVms._end_bases`); the sweep repeats a deletion that failed.
  A start creates its base and clones it under the slot's base lock, and a cancelled start gives that lock back only once the running `limactl` call ended (`lima.settled`), so no base is deleted under a clone.
  The template of a base lies beside the exported disk only while the base is created; one that a crash of the daemon left goes at its next start (`service.Bases.clear_templates`).
- Disks without flush requests (HOT-61, ADR-059 addendum 6): the udev rule
  `/etc/udev/rules.d/60-workvm-write-through.rules` sets `queue/write_cache` of every virtio disk (`vd*`, at boot and
  for every disk attached later) to `write through`, so the guest sends no flush requests.
  With `vmType: vz` every
  guest flush is an `fsync` of the disk image on the host (Lima 2.3.0 attaches every disk with
  `DiskImageSynchronizationModeFsync`, fixed in its driver, no template setting).
  Measured on a runner host (36 cores,
  31 work VMs, 7 session VMs): the work VMs sent 2 299 flushes per second (nine with test runs, 65 to 449 each), the
  host ran about 3 250 `fsync` per second, a 200-byte append of any host process took 7.14 ms on average and up to
  3.1 s, and the runner's event loop stalled while writing a log line (sessions ended when a hook decision took more
  than 10 s).
  With write through: `fsync` 2 392/s → 44/s, the append 0.42 ms on average, at most 187 ms; the VM's
  writes rose from 985/s to 1 290/s.
  **Given up:** after a crash of the host (power, kernel) the last writes of a work
  VM may be missing or its file system may need a repair; work VMs are throwaway machines (§7), whatever must survive
  goes into a repository (committed and pushed), the session's answer or the task - the session's workspace does not
  survive its VM either (ADR-072 addendum 2026-12-12).
  A guest crash alone loses nothing (the data is on the host already).
  **Session VMs keep `write back`** and their flushes: together 37 per second in the same measurement, and their
  state (journals, checkpoints) must survive a power cut.
  Do not carry the rule over to the golden "for uniformity".
- Build: `agent-runner workvm image build` (work account) → `limactl create` + `start` → provision → reboot (stop +
  start, so the smoke test sees what a clone's boot leaves) → smoke (`docker run --rm hello-world` skipped offline,
  `python3 --version`, `node --version`, every virtio disk in `write through` (`image.WRITE_THROUGH_CHECK`),
  `workvm-job selftest`, `workvm-job version` = the runner's `HELPER_VERSION` and `workvm-job list` = `[]`,
  `images/no-auto-updates-check.sh`, installed by the provisioning as `/usr/local/sbin/no-auto-updates-check`: the
  reboot empties `/tmp` with the bundle) → stop → rename `<prefix>wimg-<yyyymmdd>-<source tag>`; record
  `runner.workvm_image` `ready`.
  Between `node --version` and the write-through check the smoke test also runs `workvm-node selftest` (`image.NODE_RUNTIMES_CHECK`) and the check of the CI toolchains (`image.TOOLCHAINS_CHECK`).
  Clones are APFS clones.

## 5. Jobs inside the VM (`workvm-job`)
The runner runs every command over Lima's SSH (vsock) as `sudo /usr/local/sbin/workvm-job …`:
- `start ID CWD TIMEOUT` (command and env as JSON on stdin) → `systemd-run --unit=workvm-job-ID --collect
  -p KillMode=process [-p RuntimeMaxSec=TIMEOUT] … workvm-job _run ID`; `_run` runs `bash -lc` in the job's process
  group, writes `/var/lib/workvm/jobs/ID/{output,state.json}`.
- Vault items (helper version 6, ADR-904 stage S1c): the spec may carry `vault` = `[{name, value, as}]`.
  `start` writes
  them into the tmpfs `/run/workvm-vault/ID` (0700; `secrets.json` and one file per item of the form `file`, 0600) and
  only the names and forms into `spec.json`; `_run` reads and removes `secrets.json` before the command starts, sets
  the variables, removes the files when the command ends, and passes the output through a pipe that masks every value -
  as it is, Base64, URL-encoded and JSON-escaped, also split across reads - before it reaches the output file
  (`[hidden]`); a background process that outlives the command keeps writing through it.
  `start` sweeps the items of
  jobs that ended or are gone.
  A job whose items are gone before its command runs never runs: it ends `killed` with
  reason `vault_missing`.
- SSH agent relay (helper version 7, ADR-904 stage S1d): `agent ID`, run by the runner as a long-lived process before
  `start` of a job whose spec names `ssh_agent` (true), creates the socket `/run/workvm-ssh/ID/agent.sock` (directory
  0700, socket 0600, a tmpfs) and answers the frame `(0, "ready")`; `_run` gives the command `SSH_AUTH_SOCK` with that
  path.
  Frames on its stdin and stdout are `channel` and `length` (4 bytes each, big-endian) and the payload: each whole
  agent message of a client (1 to 256 KiB) goes to the runner as one frame of the client's channel, the client's end or
  a message beyond the bound as an empty frame; a frame of the runner goes to its client, an empty one ends it.
  The
  relay ends - every client closed, the directory removed - when the job reaches a final state, when it has not started
  within 60 s, when the runner's stream ends or sends a frame outside the protocol.
- `wait ID OFFSET LIMIT WAIT` → one JSON line `{state, exit_code, output_bytes, output_start, duration_ms}` followed by
  the raw output bytes (blocks until new output, the end of the job or `WAIT`).
- `kill ID SIGNAL`, `list`, `version`.
- `apply ROOT` (a push tar on stdin; files get the member's mode) and `pack ROOT` (a pack tar of `/workspace/ROOT`
  on stdout, its listing `{files, excluded, executable}`, files `0755` when their owner execute bit is set, else
  `0644`; HOT-62): the mirror of `workvm_sync` (§3, formats in `agent_runner.workvm.sync`).
  A refusal ends with exit
  code 2; `pack` beyond its entries or bytes with exit code 3 (`jobs.PACK_TOO_LARGE`, helper version 3, ADR-524).
- `collect FILES BYTES` (helper version 9, ADR-2488; a JSON list of paths relative to `/workspace` on stdin): the pack tar of exactly the named files and folders, also git-ignored ones.
  No link is followed, neither at the end nor on the way of a path; a link, a special file and a protected name are in `excluded`, a path with nothing there as well.
  Beyond `FILES` files and excluded entries together, or `BYTES` bytes, it ends with exit code 3 like `pack`.
- `memory ID` (helper version 5) (JOB-TIMELINE, ADR-059 addendum 8): `_run` starts a sampler beside the command that writes, every
  `MEMORY_INTERVAL` = 5 s from the start of the command to its end, one JSON line to `/var/lib/workvm/jobs/ID/
  memory.jsonl`: the job's cgroup `memory.current` and `cpu.stat usage_usec`, the VM's `MemAvailable` and its memory
  PSI `some`/`full` avg10 (percent 0..100); a slot it could not take in time is written as missing, never filled in; at the end a last
  point, the cgroup's `memory.peak` and `memory.events oom_kill`.
  `memory ID` answers one JSON line `{interval_ms,
  step_ms, started_at, ended_at, peak_bytes, oom_kills, samples}` (at most `MEMORY_MAX_POINTS` points, longer
  timelines folded) or `{"error": "not_found"}` for a job without one; the runner reads it once after the job ended,
  before the VM goes (`agent_runner.workvm.jobmemory`, §10).
- `crypt SIZE_GIB` (the task's 64-byte volume key on stdin; helper version 4, ADR-776 section 4) opens the task volume:
  a file under `/var/lib/workvm-task` of at most `SIZE_GIB` and at most the free space less a reserve of 1.5 GiB (below
  1 GiB refused), its blocks preallocated, as a plain dm-crypt device (aes-xts-plain64,
  no header; the key read as a key file, so the device key is the 64 bytes themselves), ext4 made on its first
  opening, and `/workspace`, `/tmp`, `/var/tmp`, `/root`, `/home`, the container runtime's directories, `/var/lib/workvm`
  (the jobs, `workvm-browse` screenshots) and `/var/lib/workvm-browser` (the platform browser's state) bind-mounted onto
  it; docker, containerd and the platform browser stop while their directories move.
  The loop device under the volume writes with direct I/O, set before each mount: through the page cache of the VM's disk a commit on the volume waited for what every other process had written, more than 100 ms under load (measured on 2026-12-26).
  A device that does not take direct I/O is refused (`direct_io`).
  What the task installs - `/usr`, `/opt`, `/srv`, `/var/cache`, `/var/lib/apt`, `/var/lib/dpkg` - is overlaid with its
  upper layer on the volume (the image's tree below, nothing copied), so the task's installs and its files share one
  encrypted pool; beside the volume grow only the journal (capped at 256 MiB by the image), the other logs, `/etc` and
  other services' data under `/var/lib`, which the reserve holds.
  Before, the reserve was 4 GiB or a fifth of the free
  space and the installs landed beside the volume: on a 15 GiB disk (one vCPU) that left 4 GiB for them, while a
  one-core work VM measured on 2026-12-19 had installed 6.4 GiB there (`tests/platform/images/test_workvm_sizing.py`).
  The whole opening holds a lock; a
  first opening is made under `volume.new` and each directory's copy under `<dir>.partial`, renamed only once
  complete, so an interrupted one is made again.
  Idempotent (`open`, `created`, `reopened` after a restart); a key that
  opens no file system is refused without formatting; a refusal ends with exit code 3 (`jobs.CRYPT_FAILED`).
  The
  runner opens it when it obtains a VM (a refusal there deletes the VM: `workvm_unavailable`), before every
  `workvm_exec`, `workvm_browse` and `workvm_sync` (`WorkVms.open_volume`), and before the first other call, status or
  pack after each start of the VM (`volume_ready`), with a key derived from the task's key and the VM
  (`taskwipe.folders.volume_key`); a helper without `crypt` (exit code 2) is an older image, used as before and logged
  once.
  Lifetime (HOT-60): a job is a system unit of its own, independent of the runner's SSH connection, the slot account's
  login session and its user manager.
  Its unit refuses a manual stop and restart (`RefuseManualStop`), an OOM kill of one
  of its processes does not stop it (`OOMPolicy=continue`: the command decides, the end names `out_of_memory`), and
  `_run` runs a job once.
  The answers decide from the state file and the supervisor's PID with its start time (recorded in the state
  file), never from one `systemctl` call; a supervisor gone without a final state is recorded `killed` once.
  An end that
  is not the job's own (`kill`, `timeout`, `stopped`, `out_of_memory`, `signal`, `supervisor_lost`, `not_started`, `vault_missing`) is
  `reason` in the state file and the last line of the output, `[workvm-job] <sentence>`.
  The VM is untrusted: the runner caps every answer it reads (header line ≤ 4 KiB, body ≤ `LIMIT`), validates the header
  against a closed schema and treats any other answer as `unavailable`.

Priority (HOT-45): the control channel - `sshd-vsock@.service`, through which every call of the runner and the helper
itself run, and Lima's guest agent - lives in `workvm-control.slice` (CPU and I/O weight 1000, nice -5, OOM score
-900).
Every job runs in `workvm-jobs.slice` (weight 10) with nice 10, best-effort I/O priority 7 and OOM score 500,
and the slice is capped at vCPU − 1 (`CPUQuota`, at least one vCPU, set as a runtime property at the first job start).
A job gets `PYTEST_XDIST_AUTO_NUM_WORKERS` = vCPU − 1 unless its session sets it (`pytest -n auto`).
`wait` reads the
state file while it waits and asks systemd once, for its answer.

## 6. The outside boundary (threat model `docs/platform/security/work-vm-threat-model.md`)

**Today's state that [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) removes** ([KONZEPT E-96](../KONZEPT.md#e-96), 2026-12-22): sections 6.1 to 6.4 and 6.6 describe the boundary as it runs on macOS today.
These are the slot accounts, their sudo rule and wrapper, the remount of their volume by the runner, the packet filter per account and its root watcher every 2 seconds, and the runner's fail-closed check of that boundary through `sudo -n` every minute with the tear-down of every work VM when it fails (section 6.4).
On macOS only the launcher of ADR-2020 runs, as one account without sudo (hard limit L6), and the boundary of the VMs without slot accounts is its open decision O-2020-2 (work package ML-07 of [runner-host-inventory.md](../runner-host-inventory.md)).
Until then this section holds as written and is not extended.

### 6.1 Slot accounts
- Slot accounts `<prefix>wvm00` … (ADR-059 addendum 4: as many work VMs of one core as the device's admission could
  admit - the RAM above `MEMORY_RESERVE_MIB` times the bounded overcommit (`MEMORY_OVERCOMMIT`, ADR-364) - at most 250
  (store migration `0067_workvm_slot_range`); isolation units, not a limit: the free RAM, CPU and disk decide how many
  VMs run, 05-runner.md §3.7 and §3.8; when every account is held, the least recently used idle VM gives its slot back
  at once; the former `WORKVM_SLOTS` is ignored) as macOS accounts,
  created by `agent-runner workvm install` (root): no login shell, hidden, own home `/var/agent-workvm/<account>`
  (0700) holding the Lima home `lima/` (short socket paths), on the APFS volume `AgentWorkVM` without a quota (#1855:
  it shares the container's free space; the hub allocates by the measured disk, and a volume made before with a
  quota moves to one without by `workvm unquota`).
  `_config/` of each Lima home
  belongs to the slot account (0700) like in any Lima home: Lima writes `_config/networks.yaml` at the first start
  (decision HOT-18, replacing the root-owned `_config` of KOR-29 M3).
- The mount point of `addVolume` does not survive a restart (the volume then hangs under `/Volumes/AgentWorkVM`).
  `workvm install` therefore writes `/etc/fstab` `UUID=<volume UUID> /var/agent-workvm apfs rw` and, when the volume
  hangs elsewhere, mounts it back (`diskutil mount -mountPoint`); it never adds a second volume.
  Running `install`
  again is the update step of an existing installation; `uninstall` removes the entry with the volume (HOT-25).
  The
  daemon (unprivileged) offers no work VM while the volume `AgentWorkVM` (found by name in `diskutil list`, checked
  once a minute while it is in place, every 10 s while it is away) does not hang at `/var/agent-workvm` and logs
  `runner.workvm volume_missing` at the start.
  First in every round of its task, before every other pass and the retried reconciliations, it takes a fresh look
  at the volume (never the cached answer, which serves the starts and may be up to a minute old) and mounts it back
  itself when it was unmounted while the device runs: the sudoers rule of `install` lets the runner account run as
  root exactly `diskutil unmount <UUID>` and `diskutil mount -mountPoint /var/agent-workvm <UUID>` (log
  `runner.workvm volume_remounted` / `volume_remount_failed`); while it stays away the alarm goes up once
  (`runner.alert workvm_volume problem=<missing|not_mounted|unreadable>`, audit row `runner.alert` with target kind
  `workvm_volume`) and `volume_restored` ends it; the gauge `agent_runner_workvm_volume_ok` is 0 meanwhile and the rule
  `agent-runner-workvm-volume` fires after 2 minutes.
  Without the slot homes every VM would look gone, a job list
  fails and a deletion counts as done, so every pass that stops or deletes VMs is held meanwhile: the slot pass, the
  start reconciliation of the work VMs and of the test runs (`slot_pass_held` / `reconcile_held
  cause=volume_not_in_place`, `runner.testrun reconcile_held`; the runs stay `running` and end `error` with their log
  once the volume is back, before the work VM reconciliation deletes their VMs), the idle pass, the idle pass of the
  platform browser sessions with its sweep of browser VMs, the pressure pass, the sweep, the warm pool refill (no
  image is offered, every entry would go), the pool part of giving way to a workgroup VM (`capacity.reclaim`) and the
  credit passes of the reconcile step (work VMs stop, browser sessions close).
  A VM the hub placed on another device (ML-18, §8) has no disk on that volume: the credit passes, the idle pass of the browser sessions and its sweep still end it meanwhile.
  These holds read the answer of the
  round's look.
  Every deletion a pass decides because something is absent waits for a fresh look (log
  `runner.workvm deletion_held step=<pass> ...
  cause=volume_not_in_place|volume_was_away|instance_present|relist_failed|not_relisted|look_failed`): an instance
  the slot pass
  does not find, a leftover of the start reconciliation (it stays for the next round), a row the sweep finds
  `deleting`, the orphans of the sweep and the reconciliation, a VM the idle pass would stop and the VM of a test run
  the test runs' reconciliation would delete because its job list cannot be read (the run stays `running`).
  It is
  held when that look does not find the volume in place (`volume_not_in_place`) and also when any look found the
  volume away since the pass began to gather that evidence (`volume_was_away`; the look records when it found the
  volume away, also when it then mounted it back): a look that mounted the volume back answers "in place", while
  the listing taken before it lacked every instance.
  Neither catches the volume unmounted and mounted back by
  something else than the runner's looks between the evidence and the look (macOS mounting volumes back after an
  update): the look finds it in place and recorded nothing, and the same volume mounted back keeps its device and
  the inode of its root, so nothing at the mount point tells it apart either.
  So the absence is confirmed on the
  volume itself after the look: an instance a listing lacked goes only when its slot, listed again after the look,
  lacks it too - held `instance_present` when it names the instance, `relist_failed` when that listing fails for any
  reason, `not_relisted` when its slot was not listed again right after the look (the slot pass and the leftovers of
  the start reconciliation whose instance is missing).
  Every slot that lacked an instance is listed again at once
  (each in a thread, outside the VM locks) right after the pass's look, in the same step that takes it, whichever
  deletion of the pass asks for the look first - also the deletion of a run, browser, login or CI VM or of a row left
  `starting` or `deleting`, which is not decided on its instance: no deletion of any kind stands between the look and
  the second listings, in every pass.
  A job list that failed is
  asked again after the look, and a job it names keeps the VM (the idle pass) or the run's log (the test runs'
  reconciliation).
  Something else may unmount the volume again after the look: so one more fresh look follows the
  second listings and a job list that fails again, and it holds them (`volume_not_in_place`, `volume_was_away` when a
  look found the volume away since the second listing or the second job list began, `look_failed`).
  A row left
  `deleting` and an orphan are not decided on an absent instance and need no second listing.
  What stays open is an
  unmount and a mount back by something else both between the beginning of the second listings (or of the job list
  asked again) and the look after them; the next round decides again on a new listing.
  The looks fail closed: the evidence counts as "not in place" until a look returned, and a look that raised holds
  every such deletion decided on that evidence (`look_failed`, logged once): the whole pass for the slot pass, the
  start reconciliation and the sweep, that VM or run for the idle pass and the test runs' reconciliation, which
  gather evidence per VM or run - the next VM never decides on a look that was not taken.
  The pass decides again in
  the next round.
  A pass whose evidence is complete before its first deletion (the slot pass, the start
  reconciliation, the sweep) looks once per pass, the sweep outside the VM locks.
  The one exception is the boundary
  guard (`guard_pass`, §6.4): a boundary that no longer holds ends every VM at once, whatever the volume.
  Not
  passes, and not held: the teardowns of one VM that its own event decides (a release, a pause or the end of its
  session, the end of its task, test run, login or CI job, the failed start of a new VM, a resize, a start that makes
  room - by deleting a pool entry or a stopped VM only while the volume is in place); the failed start of a stopped VM
  is held (below).
  An
  instance a deletion leaves on the volume meanwhile is deleted by the sweep as an orphan once the volume is back.
  One look at a time mounts (a lock: waiting starts and the daemon round never mount twice); a failed mount is logged
  once per absence, and a start - also the resume of a stopped VM - waits up to 90 s for it before it answers
  `workvm_unavailable` with a sentence that names the volume (log `runner.workvm unavailable cause=volume`); a tool
  call does not wait and gets that sentence at once (the resume of a stopped VM in a tool call: the tool error
  `unavailable`, "The stopped work VM could not start yet: " and that sentence).
  A stopped VM stays stopped with its
  disk meanwhile: its resume
  gives no pool entry's slot back while the volume is away (nor does a new start that waits in the queue, which
  deletes no stopped VM for its disk then either), and a
  start of it that finds no instance deletes it only
  when a fresh look finds the volume in place and its slot listed again lacks the instance (`instance_gone`; else
  `deletion_held step=resume`, the VM stopped again).
  A start of it that fails otherwise, for no transient reason,
  deletes it only with the volume in place and when it held nothing unsaved at its stop (§7): while the cached answer
  or a fresh look says the volume is away, the VM
  is stopped again as well (`deletion_held step=resume`, `cause=volume_away` for the cached answer), and so is one that
  may hold unsaved work (`resume_kept cause=unsaved`).
  The row goes back
  from `starting` to `stopped`, shielded, also when the caller is cancelled (or a step fails) after the queue set it
  `starting` and before the start (the admission, the removal from the queue's mirror, the wait for the VM's lock),
  during these looks, during `limactl start` or the ready check (once `limactl start` has ended, the instance is
  stopped; log `resume_cancelled`) or during the stop of a start kept for a transient reason, so the slot pass finds
  no row left `starting` to delete; after a start that succeeded the update to `running` is shielded as well.
  A hold
  whose cause is not the volume - the second listing failed (`relist_failed`) or
  still names the instance (`instance_present`) - is answered with a sentence of its own, that the stopped VM could
  not be started yet and is kept stopped with its disk, instead of the volume's.
  `doctor` fails `workvm_volume` `missing`/`not_mounted`/`unreadable` (warn `fstab_missing` while the entry for this
  volume's UUID is not the only one for the path); `workvm status` prints `runner.workvm.volume name=AgentWorkVM
  mountpoint=<where it hangs|-> ok=yes|no`.
- A slot whose home is missing has no Lima home and therefore no instance: the runner then lists no instance there
  and counts a deletion as done.
  While the volume of the slot homes is away nothing is deleted on that ground: the
  start reconciliation and the slot pass are held (above), and a work VM left from before the restart waits for the
  volume and is taken up again with its instance once it is back.
  Only a slot home missing while the volume is in
  place lets such a VM go (its slot, listed again after a fresh look, lacks the instance), so the daemon task never
  fails on it in a loop; a slot whose `limactl list` fails is logged (`list_failed slot=<n>`) and skipped by the
  reconciliation and the sweep.
- The runner runs `limactl` for a slot only as `sudo -n -u <account> /usr/local/libexec/agent-runner-workvm-limactl
  …`: the root-owned wrapper refuses every other account and sets `HOME`, `LIMA_HOME` and `PATH` itself.
  Its
  verb `--agent-remove-partial NAME` removes the leftover of an interrupted clone (an instance directory
  without `lima.yaml`, which `limactl delete -f` refuses) in the account's own Lima home - only a name of Lima's rule,
  only a real directory directly below `$LIMA_HOME`, never one with a `lima.yaml`, never through a symbolic link - and
  answers `removed` or `absent`; the runner never touches a slot home itself (HOT-59).
  Its read-only verb `--agent-allocated NAME…` answers `NAME KiB` (`du -skx`, block counts only, no file content) for
  each named instance directory of that home by the same rules, so the device's measured disk counts what a work VM
  and its slot's clone base really hold (#1855, `shell.SlotCommand.allocated`); an older wrapper passes the word to
  `limactl`, which refuses it, and the disks of that slot then count in full;
  `/etc/sudoers.d/agent-runner-workvm` allows exactly that wrapper as the slot accounts and, as root, the five
  read-only `pfctl` commands of the boundary check and the two `diskutil` commands that mount the volume of the slot
  homes back by its UUID (HOT-25 addendum 2026-12-04).
- Each slot has a pinned Lima SSH port `WORKVM_SSH_PORT_BASE + slot` (default base 47200, `ssh.localPort` in the
  instance).
  A work VM of a slot always lives in that slot's Lima home; a slot holds at most one work VM that is not
  stopped (stopped VMs keep their disks there and start again only in that slot, 05-runner.md §3.7).

### 6.2 Host packet filter (pf anchor `com.apple/000.agent.workvm`)
The main pf ruleset is **never loaded or changed** by the platform: the device's Cloudflare client hooks its own
anchor `com.cloudflare.warp_svc` into the running main ruleset, and loading `/etc/pf.conf` would drop it (operations
finding 1, decisions KOR-29 #22).
The work VM rules live in a child of Apple's anchor, `com.apple/000.agent.workvm`: the
macOS main ruleset evaluates `anchor "com.apple/*"`, i.e. every child of `com.apple`, before the client's anchor, and
a child is loaded with `pfctl -a com.apple/000.agent.workvm -f FILE` alone.
`/etc/pf.conf` stays untouched.
`agent-runner workvm install` (root) writes the fail-closed anchor `/etc/pf.anchors/agent.workvm`, the template
`agent.workvm.up` with the placeholder `@EGRESS@`, the root-owned watcher `agent.workvm.watch` and the LaunchDaemon
`swiss.dfx.agent-runner.pf` (`KeepAlive`) that runs it, and loads the fail-closed anchor.
Per slot account (UID `U`,
SSH port `P`), with `<workvm_blocked>` the table of this-network, loopback, private, CGNAT, link-local, multicast,
documentation, benchmark and reserved ranges (IPv4 and IPv6) and `utunN` the Cloudflare client's tunnel interface:
```
pass  out quick on lo0 proto tcp from 127.0.0.1 to 127.0.0.1 port P user U flags S/SA keep state
pass  out quick on lo0 proto tcp from 127.0.0.1 port P to 127.0.0.1 user U no state
block return out quick on lo0 proto { tcp udp } user U
block return out quick proto { tcp udp } from any to <workvm_blocked> user U
block return out quick proto tcp from any to any port 25 user U
pass  out quick on utunN proto { tcp udp } from any to any user U keep state \
      (if-bound, max 4096, max-src-conn 2048, max-src-conn-rate 2000/10)   # only while the client is connected
block return out quick user U
```
Every rule above names a slot account: the device's own traffic (runner, hub, remote access) and the client's own rules
are never affected by them (ICMP of the device is governed by the client's default deny).
The only rules that name no account are those of the unattributed guard at the end of the anchor (section 6.6).
Because our anchor is evaluated first and decides every TCP and UDP packet of a slot account with a `quick` rule, the
client's `pass out quick … to <private network>` never applies to them.
ICMP is not matched by pf's `user`, and the
client passes ICMP to the private networks; the boundary for ICMP is that no slot process sends it: Lima's user
network (gvisor-tap-vsock) does not forward a VM's ICMP out of its virtual network (it may fake echo replies).
`egress-check.sh --vm` proves it per device (`vm_lan_icmp`, with a documentation address to detect faked replies).
The anchor is named `000.agent.workvm`: pf evaluates
the children of `com.apple/*` in name order, and ours must be the first (Apple ships `100.…`, `200.…`, `250.…`).
The pass rules keep their states `if-bound`,
so a flow never continues on the physical interface after a disconnect.
No bandwidth shaping yet (decisions #20), no
global rate cap shared by all VMs, no destination logging.
The host's own addresses are reached over lo0 and therefore
refused address-independently; private ranges are in the table.
- `agent-runner workvm install --plan` prints every step (files with mode and hash, commands) and whether the hook is
  present, changes nothing.
  `install` refuses a device whose running main ruleset has no `anchor "com.apple/*"` in
  front of the client's anchor and every `pass quick` (`workvm_firewall_unhooked`).
- HOT-57: `install` reloads the watcher only through a checked sequence - `launchctl bootout`, wait until launchd no
  longer knows the job (a booted-out job stays known until its process ended; a `bootstrap` in that moment does not
  stick; only launchd's "could not find service" counts as gone), remove the state file, `bootstrap`, wait until the
  job runs (up to three attempts; an attempt whose `bootstrap` fails or whose job does not run is unloaded and waited
  for again) - and then waits until the new watcher writes `ok …` and the live anchor matches the rendered one,
  including the block rules of retired accounts.
  Only then it prints `result=ok`; otherwise it ends with
  `workvm_firewall_install` and the reason (`watcher_not_unloaded`, `watcher_not_running`, `watcher_down`,
  `watcher_unhooked`, `anchor_mismatch`, …).
  While it reloads and verifies the watcher it holds the lock
  `/var/run/agent.workvm.lock` (so does `uninstall`); the maintenance daemon leaves the watcher alone meanwhile.
- `agent-runner workvm prove` (runner account, daemon settings) asks the running daemon for a proof that it starts work VMs, and changes nothing else.
  It writes `workvm_proof_request` (`<id> <UTC time>`) into `runner.sync_state` and waits up to 900 s for `workvm_proof_result` (`<id> <cause>`, `-` for none).
  The daemon's task `workvm_proof` looks every 5 s: it checks the boundary without the cached answer, clones and starts a VM of one core (never a ready reserve VM) without a session, task or organization, checks the boundary again and deletes the VM, which must be gone within 120 s; a device that is not ready is asked again every 10 s for 300 s.
  When the VM is then still refused for RAM, disk or a slot, but there would be room with what the VMs whose test runs outlived the restart measurably hold, and the boundary holds at a last look, the answer is `occupied` with the cause `test_runs`: the start of a new VM is not proven, but the device has no fault ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)).
  Such a VM counts with the footprint of its process and the disk it wrote on its own, both measured on the host and never told by its guest, and with nothing while that is not known.
  Every other refusal stays `no_room`: a busy CPU, a shortage that is over at the last look, a disk that is not measured, and a slot that only its port blocks.
  Output `runner.workvm.proof state=<proven|occupied|failed> cause=<starting|slots|image|volume|boundary|no_room|start|delete|silent|test_runs|-> seconds=<n>`, exit 1 when `failed`.
  Every update of a runner ends with it (platform-release.md §2.5).
- `agent-runner workvm idle --from <n>` (root, read-only) answers whether the slot accounts beyond the first `<n>` run no VM: `runner.workvm.idle result=ok slots=<n> beyond=<accounts>`, else `workvm_slots_busy` with the account, or `unknown` when that cannot be told.
  The release command asks it before an `install` that would end what runs there.
- HOT-57: when the slot number shrinks (it follows the RAM), the slot accounts beyond it (`<prefix>wvm<NN>` up to 249)
  stay, but `install` first writes the wrapper and sudoers without them (the runner can no longer act as them), then
  kills every process of them before the new anchor loads (while the old anchor still names them); the new anchor ends
  with `# retired slot account` and one `block return out quick user U` per such account.
  An installation the device started itself (`agent_runner.workvm.cli` `main`, ADR-1821 section 14) refuses instead while such an account runs a VM (`workvm_slots_busy`).
  With `--check` it changes nothing and answers, before the runner restarts, whether the settings give the device fewer slots than are installed, or one the anchor blocks, while a slot account runs a VM.
  With `--check-running`, for a runner that is not restarted, it refuses such a change whether a VM runs or not (`workvm_slots_changed`).
  With `--idle` it answers as `workvm idle --from 0`: `workvm_slots_busy` while any slot account runs a VM.
  It never adds a slot: it keeps to those the installed wrapper names, which are the ones a runner counts at its start; when that wrapper names none of the slots of the settings or is an older one without a UID table, or is gone while the anchor is installed, it refuses with `workvm_slots_busy` and `unknown`.
  It refuses the same way unless every account the wrapper names and every UID the anchor blocks is found, because a lookup that fails looks like a missing account.
  `check` accepts such
  block-all rules of accounts that are not slots.
  At its start the daemon reads these UIDs from
  `/etc/pf.anchors/agent.workvm`: a VM of such a slot is marked deleted without asking Lima (`runner.workvm
  slot_retired`).
  A VM of a slot beyond the daemon's count that the anchor does not name as retired (an account lookup
  that failed at the start, a larger reserve without a new install) may still run: it stays `deleting` with its RAM
  and slot counted (`runner.workvm slot_unavailable`, logged once) until a daemon that has the slot again deletes it.
  One of a placement of the hub is marked for deletion only by the hub's word (§12.2d).
  The running daemon keeps its slot number until it restarts: its check then finds `anchor_mismatch` and ends its
  work VMs (fail-closed, §6.4), so the runner is restarted right after such an install.
  `uninstall` removes the
  retired accounts too.
- `agent-runner workvm uninstall [--keep-volume]` stops the watcher (and waits until launchd forgot it), flushes the
  anchor, removes every file of
  `install` (and the lines an earlier installer put into `/etc/pf.conf`, file only), stops the slot accounts'
  processes, deletes the accounts, the group, the wrapper, the sudoers rule and (unless kept) the volume, and then
  checks that nothing is left (`result=ok`, exit 0).
- `agent-runner workvm firewall check` (and the runner, through `sudo -n` with exactly the read commands the sudoers
  file allows) requires pf enabled, the anchor rules equal to the rendered text for the live egress interface or for
  none, the hook as the first `anchor` line with no `pass quick` before it (`not_hooked` otherwise), our anchor as
  the first child of `com.apple` (`not_first`), no `set skip on lo0`, and the table.
- A load of the filter while `check` lists the rules cuts the listing off: the kernel swaps the rules in one commit, so every packet is decided by the old or by the new ones, but it refuses the rest of a listing begun before (`EBUSY`), and `pfctl` prints the rules so far, the error on stderr and exits 0.
  Such a listing of the anchor or of the main ruleset is no result: `check` reads the rules in effect again at once, up to five times, and only a whole listing passes.
  It fails closed when every listing is cut (`anchor_unread`, `main_unread`), when a cut listing already shows a rule that must not be there, and at the first read when a whole listing deviates or is short without that error.
- With `anchor_mismatch` the check names what deviates as `<count>*<kind>` of the missing and the additional rules (for example `2*block-return-out-quick-tcp-port_25-slot`), at most six kinds each, without addresses, accounts, ports of the device or interface numbers.

### 6.3 Egress through the device's Cloudflare client (addendum 3)
- The operator installs and enrolls the Cloudflare One client on the device (managed preferences, service token,
  `service_mode warp`, `auto_connect`); the platform never handles its credential.
  Device traffic and everything the
  slot accounts send leaves with Cloudflare's shared egress addresses, never the site's address.
  No dedicated
  address, no Mesh node, no gateway VM; Cloudflare is used only on its free plans
  ([E-10](../KONZEPT.md#e-10)), a paid plan or add-on is not pursued.
- The watcher runs every 2 s and checks that the boundary is **effective**: pf enabled (`pfctl -E` when it is not -
  never `-d`), the hook `anchor "com.apple/*"` as the first `anchor` line of the running main ruleset with no
  `pass quick` before it, the anchor's rules loaded, and our anchor the first child of `com.apple` (`unordered`
  otherwise, handled like a missing hook).
  Without an effective hook (a component replaced the main ruleset) it kills
  every process of the slot accounts at once - their VMs with them - writes `unhooked` to
  `/var/run/agent.workvm.state` and repeats that every round until the hook is back; it never loads the main ruleset
  itself.
  With the hook: `/usr/local/bin/warp-cli --accept-tos status` (killed after 10 s; no answer counts as
  disconnected) contains `Status update: Connected` and
  `route -n get <resolver>` names a `utunN` → load the anchor with the pass rule on that interface; otherwise load the
  fail-closed anchor; on every change, when the anchor is empty, and every minute; state `ok <utunN or ->`.
  The state
  is written atomically every round and removed when the watcher ends; a state file older than 30 s belongs to a
  watcher that no longer runs and counts as none (`watcher_down`, HOT-57).
  When the
  client disconnects or updates itself, the routes return to the physical interface and the pass rule stops matching
  at once (fail-closed does not depend on the watcher); after the reconnection the watcher opens again by itself.
- Rehearsal: `images/workvm/host-rehearsal.sh` (root, a test device with the client) runs plan, install of one slot,
  the checks, a disconnect/reconnect and a restart of the client's service, and the uninstall, compares the state
  with the state before, and uninstalls by itself after a deadline when the operator's session breaks.
  Before the install it loads a scratch anchor no ruleset refers to while it lists it, and checks that `pfctl` names every listing the load cut off with its `DIOCGET…: … busy` error (`cut_listing`; no cut provoked is a failure, because nothing is proven then).
- The work VMs resolve through Cloudflare's public resolvers (`.dns` of the clone), through the same tunnel; the host
  resolver is off (it would ask the site's resolver when the client is down).
- `images/workvm/egress-check.sh --account <slot> --site-ip <site address> [--vm NAME] [--disconnect-test]` (root,
  operator) checks on the device: client connected, egress rule loaded, the slot leaves with a Cloudflare address
  (Cloudflare trace, ipify IPv4/IPv6, HTTP/3), never the site address; port 25, the LAN gateway, the host's LAN
  address and the host loopback are blocked; with `--disconnect-test` the slot has no internet while the client is
  disconnected and gets it back after reconnecting.
  It also checks pf enabled, the hook in front of the client's
  anchor, the client's anchor still hooked, and from inside a VM a 50 MB transfer (the tunnel's MTU is 1300).

### 6.4 Fail-closed and test mode
- Outside `TEST_MODE`, `workvm.request` succeeds only when `firewall check` passes; otherwise `workvm_unavailable`.
  The daemon task `workvm_guard` checks every minute and ends every live VM when the check fails (`guard_pass`).
  It is a task of its own, so no other pass that hangs keeps a VM running without the boundary.
  Its first round follows the first try of the start reconciliation, at most a minute later.
  Without the client the check still passes (fail-closed anchor) and the VM runs without internet.
  The host filter is the boundary to the device and the other VMs, not only to the internet, so no VM runs without it.
- What the guard does with a VM, all of them side by side:
  - the work VM of a session or task, and one the hub placed here: it gets at most 5 seconds to write its page cache to its disk, then its processes on the host are ended by force (`limactl stop -f`), and its network with them.
    A start or stop in progress does not hold this up: the VM is ended by force first and settled once that step is over.
    A VM in the middle of its stop gets the same 5 seconds before that, a VM that is only starting none.
    It stays with its disk also when Lima's stop fails because of that end and nothing in it was unsaved.
    When that step still holds the VM's lock 30 seconds later, the round ends without it and the next one goes on.
    It stays `stopped` with its disk (log `runner.workvm stopped … reason=failed unsaved=not_looked`): a look for unsaved work would keep it running, so it counts as unsaved.
    Its running jobs and processes end (`lost`).
    One that Lima cannot end stays `stopping`, and the next round tries again: the slot pass sets no VM `running` while the boundary does not hold.
    The next request or call of its session asks for that end once more; while it is not confirmed the answer is `workvm_unavailable` and the files stay.
    A start of a stopped VM that the guard ends is no failed start: the VM stays stopped with its files, also one with nothing unsaved in it, and the answer names the boundary (log `resume_kept … cause=boundary`);
  - a pool entry, a new VM that never ran, the VM of a test run, CI check, browser or login, and a VM of a slot the daemon cannot act as (§6.1): deleted (reason `failed`).
  - The log line `runner.workvm boundary_failed stopped=<n> deleted=<n>` counts both.
  - The pool entries are taken out of the pool before the live VMs are read, so a VM assigned from the pool meanwhile ends too.
  - Once begun, the ending goes on to its end also when the daemon stops meanwhile.
  - When a step before the forced end fails or the store does not answer within 2 seconds, the forced end follows all the same, under the VM's lock, so it never meets a VM that was started again.
    While the store has not named every live VM and pool entry, those Lima lists are ended, each after at most 5 seconds for its page cache, and a slot Lima cannot list is asked again every 5 seconds.
    When the store names them within 30 more seconds, they are ended as if it had answered in time.
    A VM the guard deletes is ended by force before its deletion begins, since that may wait for the store, and is not asked for its jobs then.
    An end Lima refuses is tried again every 5 seconds beside the deletion, and the round waits at most 30 seconds for the end and the deletion, which go on after it.
    A VM that came up since the store read its row as starting is no new VM: a session may have written to it, so it keeps its disk.
    A new VM that becomes ready only after the guard began is refused and deleted, since no session had it yet.
    A new VM whose start the boundary refuses, or the guard ends, is answered `workvm_unavailable` with that reason, also when the boundary holds again by then.
    A pool entry whose deletion Lima refuses is stopped by force, and the sweep deletes it.
    The clone base a deleted pool entry leaves goes with the sweep as well, so the round does not wait for the store.
  - An ending that the daemon's stop cuts off still hands over its `limactl stop -f`, and the daemon's end waits for that call within its time limit (log `runner.workvm boundary_cut_off instance=<name>`).
    The reconciliation at the next start of the daemon then sets the row of a session's VM `stopped` with its disk and deletes the others.
  - Every other work VM that Lima lists on the device as running, or possibly running, is ended by force as well and keeps its disk (log `runner.workvm boundary_rest slot=<slot> instance=<name> ended=true|false`).
    That is one whose row or pool entry could not be read or taken out, one whose deletion failed, and one without a row.
    The next round tries again what Lima refuses.
  - A start that was asked for before the forced end or the deletion of its VM never leaves it running (`Lima.start`): it makes no further attempt, and after an attempt under way it ends the VM again.
    The guard ends every start of a work VM asked for so far before it reads anything, so this holds for a VM no list names as well.
    A new VM looks at the boundary and at its row again right before its clone.
  - A VM that was started again since the guard began, after the boundary came back, stays: neither its row nor Lima's list ends it, and a start waits for a forced end still under way.
  - After a restart of the daemon a VM listed neither as running nor as stopped (`Broken`) is `stopping`, not `stopped`, until its end is confirmed.
  - Limit: when the process of the daemon ends before these calls do (its time limit at the stop, a crash), a VM may run on until the first round of the next daemon.
- A stopped VM does not start while the boundary does not hold: the call or request is refused with the reason and the sentence that the VM is kept with its files.
  It starts again with its disk on the next call once the boundary holds (§7).
  The time a stopped VM is kept (`decisions.idle.workvm_keep_stopped_s`) does not run meanwhile, since no session can fetch its files, and it is not deleted then, neither for its age nor for its disk.
  A stopped VM goes for its age or for its disk only while it is still stopped since the stop that was looked at: one a call started again, one a call waits for, or one whose keep time the guard renewed meanwhile, stays with its files.
- HOT-57: the runner's check includes the watcher: without a fresh `ok` state no new work VM starts (`watcher_down`)
  even when the anchor loaded once still looks right.
  Running work VMs are ended at once on every other problem;
  a watcher that is only missing (the filter itself matches; the pf anchor stays loaded without the watcher) is borne
  for 3 minutes - the reload of every `workvm install` leaves a gap of seconds without a fresh state, and an update
  must not end the running work VMs - and the check is repeated every 10 s meanwhile.
  The alarm waits for the store beside the check, so it holds no end of a VM up.
  When the boundary does not hold
  (any other problem, or the watcher missing longer) the alarm goes up once: log line `runner.alert workvm_boundary
  problems=<codes>`, audit `runner.alert` (`{alert: workvm_boundary, value: <number of problems>}`, target kind
  `workvm_boundary`, target the first problem), metric `agent_runner_workvm_boundary_ok` 0 (alert rule
  `agent-runner-workvm-boundary`); `runner.workvm boundary_restored` when it holds again.
  With `anchor_mismatch` the log line also carries `missing=<kinds> additional=<kinds>` (§6.2, `-`: none).
  `doctor` fails
  `workvm_boundary`.
  The refusal tells the session the real reason (the boundary does not hold right now, it is back
  within minutes during an update, otherwise the operator is alerted; ask again in a few minutes at the earliest).
  The
  maintenance daemon (root, every 15 minutes) loads an installed but not running watcher again
  (`workvm_watcher=repaired|repair_failed|busy` in its result; `busy`: `workvm install|uninstall` holds the watcher's
  lock).
- `TEST_MODE` (hermetic tests and the build device): slots may be the runner's own account (`WORKVM_SLOTS_SELF=1`),
  no pf, internet through Lima's user network directly – refused by the runner outside `TEST_MODE`.

### 6.6 Known limit of the per-account filter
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

Unattributed guard (the same on every device with work VMs, no option and no setting): every anchor `install` renders ends, after the slot and retired rules, with:
```
# unattributed guard (spec 13 section 6.6), the same on every device
block drop out quick proto tcp from any to <workvm_blocked> flags S/SA user unknown
block drop out quick proto udp from any to <workvm_blocked> user unknown
block drop out quick on ! utunN proto tcp from any to any flags S/SA user unknown   # without a tunnel: no `on`
block drop out quick on ! utunN proto udp from any to any user unknown
```
- `user unknown` is pf's user of a packet whose socket lookup found no socket: the part of the packets that match no slot rule because pf attributed them to no account.
  Packets pf attributes to the runner, root or any other account that is no slot also match no slot rule; the guard does not cover them.
- The rules are not tied to an account: they also drop a new connection of a device process whose lookup failed once, which its sender repeats (TCP SYN again, UDP clients again); forwarded new connections off the tunnel are dropped as well.
  TCP replies and established TCP flows (no SYN), packets of an existing pf state, RSTs of the kernel, ICMP and inbound packets are not affected; an unattributed outbound UDP datagram is dropped whatever its flow, also a reply, unless a pf state passes it.
- The guard is part of every anchor file `install` writes (fail-closed, sample and up template), so the watcher loads it at boot and with every tunnel change; with `on ! utunN` a tunnel that changed its interface stays closed until the watcher loads the new one.
- `check` (runner, `doctor`, `workvm status`) and `verify` always expect the guard: an anchor without it - loaded by an installation before it - is `anchor_mismatch`, an empty one `anchor_missing`, so a device whose runner is newer than its installation starts no work VM until the release's `workvm install` has loaded the guard (fail-closed); the runner's restart has ended its work VMs before.
- pfctl's ruleset optimizer leaves out a block rule that a later block rule of the same run of block rules covers; on the fail-closed anchor that is each slot's lo0, table and port 25 blocks and the guard's two table rules (seen with `pfctl -nv` on the devices: 4 guard rules with a tunnel, 2 without).
  `check` compares direction, `quick`, interface (with `!`), protocol, port, user, table and the flags of block rules, accepts exactly the omissions such a covering rule makes redundant, and refuses every other missing or additional rule.
- It does not cover a packet pf attributes to another account, a pf state from before, pf disabled until the watcher enables it again, or a missing hook; it is not the boundary independent of pf that KOR-29 #34 describes.

### 6.5 Template settings
`mounts: []`, no port forwards (`portForwards` ignore all; `guestIPMustBeZero: false`), `ssh.overVsock: true`,
`ssh.loadDotSSHPubKeys: false`, `forwardAgent: false`, `propagateProxyEnv: false`, `hostResolver.enabled: false`,
`dns:` Cloudflare's two public resolvers (set per clone), no `param`; the clone gets fresh SSH host keys and
machine-id at first boot (cloud-init new instance-id).
## 7. Capacity, lifetime, restart (temporary VMs, ADR-059 decisions 8 and 11)

> Target of [ADR-5898](../adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)): a work VM that has done its work is deleted completely, no idle work VM is stopped with a kept disk, and only a work VM its session expressly ordered kept stays, stored centrally and not on a device.
> This section changes with the pull requests of steps 3, 5 and 6 of ADR-5898 and describes today's state until each of them is merged.

- RAM budget of 05 §3.4 shared: a work VM holds `memory_mib` while `starting|running|deleting`.
  A new work VM is
  admitted by the device admission (05 §3.8: RAM above the host reserve, enough cores really idle - the host's reserve
  of about 1–2 cores and 1 core for a session's start above the 1 core its boot takes, Release 44 -, the
  measured disk room, no session waiting), never by a fixed number - also browser VMs (§13) and test run VMs (§12); sessions come
  first - idle task and session VMs give way when a workgroup VM needs their RAM, running work is never ended for it.
- The hub owns the waiting list (§2).
  A runner keeps cancellation handles for calls awaiting a hub decision.
  It reserves no local memory or slot while waiting.
  On a safe release (ADR-631) the old session withdraws its request and the successor requests a fresh grant.
  A busy session retains its workspace.
  The hub never forwards commands or workspace content to another runner.
- **A work VM works or is deleted** ([ADR-5782](../adr/5782-a-work-vm-works-or-is-deleted.md), 2027-01-02): the runner never stops a work VM of its own accord to keep its disk.
  Wherever this document says so - idle, a session that ended or was suspended, a slot or memory given to another VM, an organization without credit -, the runner deletes the VM instead, with that reason and without a look for unsaved work (`WorkVms.retire`).
  The log line is `runner.workvm deleted workvm_id=<id> … reason=<reason>`.
  A VM on another device ends with its placement.
  A stopped VM that still exists - one from before this rule, or one a failure left stopped - is deleted by the next idle pass without a keep time, while the network boundary holds and the volume of the slot homes is in place.
  What this document says of a stopped VM (its resume, its keep time `decisions.idle.workvm_keep_stopped_s`, the give-back for suspended sessions) holds only for those until that pass, and for the disk of a placement the hub keeps on its target.
- **Slots** (ADR-059 addendum 4, 05-runner.md §3.7): a slot is held only by a VM that is not stopped.
  An idle VM (no
  call, no call in progress and no running job for `decisions.idle.workvm_s`, default 600) is **stopped**
  (`workvm.state` `stopped`, reason `idle`; the chat line "Arbeits-VM angehalten, ungenutzt – startet bei Bedarf
  neu"), keeps its disk and starts again in its own slot on the next call or request; the slot pass of the daemon
  task frees slots whose VM is gone, no longer runs or whose sessions all ended (held while the volume of the slot
  homes is away, §6.1).
- **Teardown** (`limactl delete -f`, row `deleted`, `workvm.state` `deleted` with reason and runtime): `released`
  (`workvm.release`; also a main session's own start in flight that `workvm.request` of the task VM gives up, §7),
  `idle` (a stopped VM after `decisions.idle.workvm_keep_stopped_s`, default 86400, or the oldest stopped
  VM when the measured disk room is short for a waiting request, one that held nothing unsaved first), `session_ended`
  (scope `session`: its session reached a final state or `stopped`; scope `task`: no session of the task is in an
  active state any more, and after an end for a move of the workgroup VM no job runs in it, 05-runner.md §3.6 step 0), `task_closed` (the device state names the session's task closed, `task_closed: true`: the
  reconcile step `workvm` deletes every VM of the task at once, KOR-43; when the stop hint ends the task's session
  first, its VMs go with the session, `task_closed` when the runner already knew the task closed, else `session_ended`), `failed` (start failure, unhealthy helper),
  `restart` (the runner started and found a run, browser or login VM, the start of a new VM or a deletion the restart cut off, or a VM
  without instance; the cut start of a stopped VM keeps it with its disk; the work VMs of the sessions go on, HOT-42), `run_ended` (the VM of one test run, §12),
  `credit_exhausted` (a run VM whose run the credit ended), `browser_closed`, `browser_idle` and `vm_lost` (browser VMs,
  §13.2), `session_paused` (the stopped VM of a suspended session that held nothing unsaved, "Paused sessions" below), `resized` (the VM was smaller than the resource declaration of a
  job's script and was replaced by a larger one, §2.1), `placement_ended` (the hub's placement of the VM on this
  device ended, §12.2d).
  Runs still `running` at teardown are recorded with
  state `lost`.
  The teardown is shielded from cancellation and waits (at most 300 s) for the memory timeline reports of the VM's ended jobs (JOB-TIMELINE); no log is captured any more (ADR-080, addendum of 2026-12-12).
  When Lima fails to delete, the row stays `deleting` (its slot is not given back) and the daemon task's sweep deletes
  it again every minute; the sweep also deletes own `wvm-` instances without a live row or pool entry; it is held while the volume of the slot
  homes is away (§6.1).
- **Paused sessions** (KOR-43, ADR-080 §4): a session the guest reports `suspended` stops the VMs it works in
  (`limactl stop`, state `stopped`, `workvm.state` `stopped` with reason `session_paused`) – its session VM, and the
  task VM when no other session of the task is active – unless a job still runs in it.
  Its disk is given back before the keep time (#2959): right before every stop of a task or session VM the runner looks
  for unsaved work in it (`agent_runner.workvm.unsaved`), and the pass `give_back_pass` of the daemon task deletes
  (reason `session_paused`) a stopped VM that held none, once every session that could still use it is suspended, its
  session VM - where the workspace lies - is still the one of the last exchange of files, and its newest checkpoint is
  complete and later than that exchange.
  The step that marks the VM for deletion checks again that the same sessions are suspended and that nothing used the VM, since a session may come back meanwhile.
  Unsaved is:
  - every file outside `/workspace` written since the VM got its task volume, also in `/tmp`, in a hidden directory, in
    a Docker volume or of a container that no longer runs, and every `.git` there.
    Left out are only named places: the trees of the system and its package managers, the state of the image's services,
    and the caches, settings and histories the tools keep in a home directory (`SYSTEM_TREES`, `INSTALLED`,
    `HOME_CACHES`, `HOME_FILES`), but not the private keys in `~/.ssh` and `~/.gnupg`;
  - every `.git` below `/workspace`, also in a git-ignored directory;
  - every file there that `workvm_sync` would bring back and that differs from the workspace: changed or new in the VM,
    or deleted there without the deletion being brought back;
  - every entry there that `workvm_sync` leaves out: git-ignored, protected such as `AGENTS.md`, a link, special,
    unreadable, deeper than 128 directories, or with a name of other than printable ASCII characters.
    Exempt are dependencies and caches a tool makes anew (`REMADE`, for example `node_modules`) and mirrored files that
    still have their content; only the execute bit of such a file is not compared.

  Any doubt keeps the VM as a stopped one: a job, a background process of a job, also one started through `su -`,
  `systemd-run` or an SSH connection inside the VM, a container, a service or cron table
  the task made or installed (whether it runs or not), or a call that still runs, a look that fails or takes longer than 30 seconds, a VM that does not answer, a runner restart since the last mirror, a last mirror of only a part of the workspace, a missing
  or incomplete checkpoint, a session VM that is gone or was replaced since (the work VM may then hold the only copy), a
  file that only the workspace of an ended session holds, a subagent's own VM (it has no checkpoint of its own).
  A VM the hub placed here (§12.2d) is never given back this way: its placement ends it.
  The log line `runner.workvm stopped` names the cause (`unsaved=none|in_use|git_directory|odd_name|outside_workspace|changed_files|deleted_files|left_out_files|unknown_mirror|unreadable|not_looked|owned`; `not_looked`: ended by the boundary guard, §6.4; `owned`: a VM whose owner ends it, such as a placed one).
  When Lima fails to stop a VM that may hold unsaved work, its processes are ended by force and it stays stopped with its disk; one that still runs then goes on as `running`, and the next stop tries again.
  After the resume the next call gets a new VM with the workspace; installed packages and the output of old jobs are
  gone with the old one.
  The VM of an idle session stays, since it may wait for a test run or a review.
  On a platform device the
  reconcile step `workvm` stops every running work VM of an organization whose credit is used up (reason
  `credit_exhausted`; while the volume of the slot homes is away, §6.1, only a VM on another device, which it deletes, below).
  A stopped VM holds no slot, no RAM and costs no runtime; the next call or `workvm.request` of
  the session starts it again (state `created` again; without credit: `credit_exhausted` / `unavailable`) through the
  queue, in its own slot once that slot is free and its RAM fits.
  Before the queue it waits for the volume of the slot
  homes as a new start does (a `workvm.request` up to 90 s, a call not), and the VM stays stopped: a `workvm.request`
  is answered `workvm_unavailable` with the volume's sentence, a call the tool error `unavailable` with "The stopped
  work VM could not start yet: " and that sentence (§6.1).
  A VM that does not start and may hold unsaved work stays stopped with its disk: the call or request is refused (`workvm_unavailable` or `unavailable`) with a sentence that says so and that `workvm.release` gives it and its files up.
  Without that it goes as every stopped VM does: after `decisions.idle.workvm_keep_stopped_s` since its last stop (a failed start does not renew it), when the disk is short and no VM without unsaved work is left, or with its session.
  When neither `limactl stop` nor the end by force is confirmed after a failed start, the row is `stopping`, not `stopped`, so its slot stays taken and the guard and the slot pass go on with it, also when Lima does not name the instance (the volume went away).
  The next request or call of its session asks for that end again: once it is confirmed the VM starts as any stopped one, else the answer is `workvm_unavailable` and its files stay.
  Only Lima's status `Stopped` confirms an end: a VM listed `Broken` (one of its two processes is gone) is ended by force first, and it is `stopping` while that fails.
  A VM that may have run until then gets at most 5 seconds before its end by force to write its page cache to its disk; one that only failed to start gets none.
  A `stopped` VM whose instance runs after all is ended by force the same way and stays `stopped`: another VM may hold its slot.
  The cleanup of a failed start leaves the VM alone when another call started it again meanwhile.
  One that held nothing unsaved at its stop, or whose instance is gone, is deleted (`failed`) and a new one obtained -
  unless Lima's start failed for a reason of a busy device (its host agent came up too late or ended during the start,
  already tried three times by `Lima.start`): then the VM stays stopped with its disk and the call or request is
  answered `upstream_error` (retryable) with that reason, up to three times in a row (HOT-42); and unless Lima found
  no instance while a fresh look does not find the volume in place, a look fails, or its slot listed again still
  names the instance (`instance_gone`, §6.1), or the start failed otherwise while the volume is away (§6.1): then the
  VM stays stopped with its disk, the log says
  `deletion_held step=resume`, and a `workvm.request` is answered `workvm_unavailable` with the volume's sentence, a
  call the tool error `unavailable` with "The stopped work VM could not start yet: " and that sentence - when the
  second listing failed or still names the instance, with the sentence that the stopped VM could not be started yet
  and is kept instead of the volume's. It
  is deleted after `decisions.idle.workvm_keep_stopped_s` stopped.
  A stopped VM whose slot another VM holds is deleted without the mark `deleting`, which would hold the slot (`workvm_slot_held`); when Lima fails it stays stopped and a release of it answers `upstream_error`.
  The runner runs at most one `limactl start` per CPU of
  the host at once (workgroup and work VMs; the platform device: 36), no fixed number; a failed start counts in
  `agent_runner_workvm_start_failures_total` (alert `agent-runner-vm-start-failed`).
- Implicit request: `workvm_exec` and `workvm_browse` of a session without a VM create a task VM of 1 core, the one size of a work VM (`cpus: 1`, a declaration of 1 core or neither, the hub's default, §2; a larger `cpus` is refused, and a larger declaration while the hub caps the scope `task`, §12.0a)
  (same limits, queue and boundary checks as `workvm.request`; announced by the `workvm.state` `starting` event, so
  the panel counts down, and recorded by the `created` event with `implicit: true`).
- Implicit start in flight: a cold start can take minutes, longer than one tool call may wait.
  The runner keeps the
  start in progress per scope - the task (main sessions), or the session of a subagent, as the session's VM is
  resolved - and runs it as its own asyncio task.
  A further `workvm_exec` or `workvm_browse` of the scope joins that
  start instead of starting another VM (the lookup and the insertion of the marker happen without a suspension point,
  so concurrent calls never start twice); the call waits for it within its budget and answers `starting` (§3) while it
  goes on, and the start goes on when a call gives up.
  The marker goes when the start ends - created, failed or
  cancelled.
  A start that fails or is cancelled is logged (`runner.workvm implicit_start_failed workvm_id= scope=
  error=<code or exception type | cancelled>`), and the countdown ends with exactly one `deleted` event (reason
  `failed`; `resized` and `released` below): a row it already inserted is torn down with its instance like any VM (shielded `delete`, which writes the
  event), so no `starting` row keeps its slot.
  Every call waiting for a failed start gets the failure (`unavailable`,
  "No work VM could be obtained: ..."); when none waited - a cold start takes far longer than a call waits - the
  failure is kept and answered once to the next `workvm_exec` or `workvm_browse` of the scope before any new start;
  when it is a queue time-out, the scope's kept place in the queue is kept for its full time again from that answer on
  (§2).
  A start cancelled for a larger one hands its place in the queue on to it (§2).
  A kept failure is forgotten when the scope itself gets a VM through `workvm.request` (a main session's own session
  VM leaves the task scope's failure), when its session ends (the task scope's with the last active session of the
  task) and when its task closes.
  A session end or task close first cancels a start of those scopes still in flight
  and waits for it - until none is left: a call that was resizing it answers the cancellation instead of starting the
  scope again -: it is torn down like any cancelled start (one `deleted` event, no live row) and keeps no failure,
  so no start runs on for an ended session or a closed task.
  A main session that gives its own scope up (ADR-390:
  `workvm.release` with scope `session`, or `workvm.request` of the task VM) cancels the start of its own scope in
  flight the same way, also a larger one a resizing call begins meanwhile, before it forgets that scope and its kept
  failure: what the start left goes with reason `released`, `workvm.release` answers `released: true` with the ID of
  the start it cancelled when no row of the scope is left, and a call that was resizing that start answers the
  cancellation instead of starting the scope again.
  A subagent's `workvm.release` (it works only in its own session
  VM, whatever `scope` it names, §2) cancels its own start in flight the same way: what the start left goes with
  reason `released`, and the answer is `released: true` with the ID of that start when no row of its scope is left.
  The teardown of a failed or cancelled start itself
  cannot be cancelled: it runs shielded to its end, a cancel that arrives meanwhile takes effect afterwards, and a
  start that is already being cancelled is only waited for, not cancelled again.
  Calls waiting for a cancelled start get `unavailable` ("The start of the work VM was cancelled ..."); the next call
  starts anew.
  Markers and kept failures live in the runner's memory only: a restart forgets them, and the
  reconciliation deletes what a start left (reason `restart`).
- Credit (KOR-43): on a platform device an organization whose credit is used up gets no new work VM or run VM
  (`credit_exhausted`).
  The tool waits within its `wait_seconds`; a queued request answers `unavailable` with "capacity
  queue" text and keeps the place.
- Disk of the device (built, #1855, contracts/changes/DISK-MEASURED.md): the device measures and the hub decides
  (rule E-76).
  The runner reports the free space of the container that holds the VM storage and what every VM disk
  that is not deleted may still take (its nominal size less only the blocks known to be its own), per volume - also a
  legacy work volume with a quota of its own -, and the hub grants a work start or places a session only where the
  disk fits by those figures less what it granted on the device since they were measured; no host reserve, no class
  exception and no quota of the device's own.
  The runner keeps only the last physical check of a clone: the measured
  free space holds the clone's own disk, at least the disk of its base (Lima never shrinks a disk).
  A request that does
  not fit waits like RAM, and a ready pool entry or the oldest stopped work VM gives its disk back first.
- The organization RAM share is not built (decisions #31): one central queue; the per-task, -organization
  and -owner VM counts bound one organization.
- Warm pool (stage b, built): the hub's `decisions.pool.workvm` (1 by default, 0…16; ADR-820) started, unassigned clones of `POOL_CPUS` (4) cores and 8 GiB of the
  current image in `runner.workvm_pool` (`starting` → `ready`).
  A pool clone is the device's own reserve, no size a session can ask for: a work VM has 1 core (§12.0b), so no request of a session takes one while the hub caps work VMs.
  A request of the pool's cores with an empty queue takes the oldest
  `ready` entry: one transaction deletes the entry and inserts the `runner.workvm` row with the same Lima name and
  slot (`running`), then one helper call (`list`, 5 s) confirms it; an unhealthy entry is deleted (`failed`) and the
  request continues on the cold path.
  Runtime starts at the assignment (pool time is device overhead, not attributed).
  The daemon task refills at once after an assignment and every minute: never while a request waits, never when less
  than two pool entries of RAM are free (the last one stays for a cold request), never without a ready image and a
  passing boundary.
  Entries of an older image are deleted.
  A waiting request of the pool's cores at the head of the queue takes a ready
  entry; a request that finds no slot or RAM deletes the oldest ready entry first, but only when the RAM of all ready
  entries would make it fit.
  Boundary failure and restart delete the pool.
  Every other number of cores is always cloned on demand.
  Log lines `runner.workvm pool_ready slot= start_ms=` (cold start time of the device) and `created … pooled=0|1`.
  The pool keeps entries only while the hub's device state names `warm_pool` true (the switch `warm_vm_pool` of `src/agent_hub/features.json`, [ADR-1824](../adr/1824-vms-only-on-demand-the-warm-reserve-behind-a-switch.md)).
  False, and a device state without the field, means no entry: none is started or handed out, every entry is deleted by the next pass while the volume of the slot homes is in place, and an entry whose start ends after the switch went off is deleted instead of becoming ready.
  Before the first device state after a start the switch starts and deletes nothing; the entries of the earlier daemon go with the restart as above.
  Log line `runner.workvm warm_pool state=on|off|unknown`, once per change.
  A value that is no boolean is kept off and logged visibly as `state=unreadable cause=decision_missing` (ADR-820 §5).
- Start phases (measurement only): every start of a work VM (any scope) logs `runner.workvm start_phases workvm_id=
  scope= pooled=0|1 queue_ms= clone_ms= boot_ms= ready_ms= total_ms= held_back=` - waiting in the capacity queue (from
  entering it to the row insert or the pool assignment), clone (the slot's base and `limactl clone`), boot (`limactl
  start`) and the ready check (until the job helper answers); a VM from the warm pool has no clone, boot or ready phase
  - and adds them to the device counters `agent_runner_workvm_starts_total`, `agent_runner_workvm_cold_starts_total`
    and `agent_runner_workvm_start_<phase>_seconds_total` (08-monitoring.md section 3).
    `held_back` names what held the
    start back at its last look in the queue (`turn`, `cpu`, `memory`, `disk`, `slot`; `none`), or, for a start the hub
    admits, the reason the hub named last in `held_back` of its answer `waiting` (`turn`, `busy`, `disk`; its `refused`
    keeps the reason of the device's own check; ML-16, contracts/changes/ML-16-WORK-START-HELD-BACK.md).
    A placed start (ML-18, switch `work_vm_anywhere`) gets `held_back` too: its reason, judged over every eligible device
    of the workgroup (`agent_hub.workplace.store.admit`), is `turn`, `ineligible`, `refused` (only a device that a short
    while ago refused the ticket's placement or let its placement lease expire before the VM started could take it; a
    running VM that is lost leaves its ticket closed), `disk` or `busy`, with the caller's figures, each
    null where the hub read none; as above, a `refused` keeps a reason the device's own check named (`_hub_held`).
    While such a start waits, the answer `starting` of `workvm_exec` and `workvm_browse` gives the hub's sentence of
    `held_back` in place of "Waiting for central VM assignment" (a hub before ML-16 names none); the hub's first answer
    that is no wait (a move, a grant, an end) drops that sentence, whose figures were those of the wait.
    A wait the queue deadline ends (`timeout`) names that sentence in its error, also for a `test.run` the hub admits
    on its session's device.
    The error of a test run the hub places itself (ADR-1776, on any device) names the hub's reason and what the run
    needs, without a device's figures.
    A failed start logs
    `start_failed` as before and is not counted.
- Slow start (owner, 2026-12-03): a request (new or stopped VM) that waited longer than 60 s in the queue logs
  `runner.alert workvm_start_wait workvm_id= queue_s= held_back= outcome=` (`started`, or `timeout`, `cancelled`,
  `failed` when it left the queue without a VM; `workvm_id=none` before a VM was known) and writes the audit row
  `runner.alert` `{alert: "workvm_start_wait", value: <seconds>}` with target the work VM; `agent-runner doctor` fails
  `workvm_queue` while a request has waited longer than 60 s (its mirror row goes once it got its slot: the clone and
  boot that follow are no wait); with `stuck` it reports `granted_s`, the time since the queue last granted a request
  its VM, and the runner release's preflight - not the device - lets a queue that granted within 900 s pass as normal
  load (ADR-953 decision 2).
  Both are the release's operational check (runbooks/work-vms.md §4).
- Pace (owner, 2026-12-03): a busy CPU (too few cores really idle, 05 §3.8; before Release 44 the 1-minute load over
  the admission's bound) holds a work VM back only while
  another start boots - the starts go one after the other at the host's pace; a workgroup VM, a CI VM and the pool
  refill keep the hard bound.
  During rollout an older device's heartbeat reports the RAM of its waiting work VMs (`memory_queued_mib`), and
  the hub leaves it out of the device's free RAM for the capacity warning only: the warning then names the queue
  (`queued`, CAPACITY-STATE) - not the memory while the RAM itself is free.
  The queue orders nothing: a new session goes
  to the eligible device with the smallest occupancy, then the lowest load score (ADR-1452, ADR-819 §4).
  But a device whose queue waits for RAM (`memory_queued_mib`
  above 0 or the reason `queued`) is *strained* and gets no new session while another eligible device is not strained
  (ADR-819 §5 point 8, ADR-910); the work of the tasks already on it stays there unless ADR-631 moves them.
- Scale: one device holds as many work VMs as its measured room admits (ADR-364 and its addendum of 2026-12-15: the
  RAM really free above the reserve less the VMs still settling, within the device's count of VMs and its slot accounts;
  without a measurement the bounded overcommit, less what the workgroup VMs hold); more parallel agents need more
  execution devices (ADR-059 decision 11).
- Installed slots (HOT-45): the daemon offers the slot accounts that exist, from `wvm00` on, up to what the admission
  could admit.
  A device installed with fewer accounts than its RAM holds (an older installation) works with those and logs
  `runner.workvm slots_short installed= possible=` at the start - before, it counted the RAM's number and its
  boundary check failed for the missing accounts.
  `agent-runner workvm install` adds the missing accounts.
- Health and alarm (HOT-45): the daemon task `workvm_health` asks every running work VM's job helper (`list`, 20 s)
  every 30 s; test runs report their polls too.
  A VM that has not answered for 2 minutes raises the alarm once: log
  line `runner.alert workvm_unresponsive workvm_id= slot= scope= silent_s=`, audit `runner.alert` `{alert:
  "workvm_unresponsive", value: <seconds>}` with target the work VM, and the device gauge
  `agent_runner_workvm_unresponsive` (08-monitoring.md section 3).
  The next answer ends it (`runner.workvm
  answers_again workvm_id= silent_s=`).
  The teardown of such a VM does not ask it for its open runs (they are recorded
  `lost`), so a release no longer waits for calls that time out.
- The guest's own link to the hub (ML-06, first part; [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-7 and D-2020-9; switch `guest_hub_link`; `contracts/changes/ML-06.md`): the device calls the hub's guest link routes only while the hub's device state names `guest_links`.
  Absent (the switch off, an organization's own device, an older hub), nothing below happens and every VM is asked as above.
  A `guest_links` that is no boolean is treated like an absent one, and the device logs it once as `runner.workvm guest_links state=unreadable cause=decision_missing` (ADR-820 §4 and §5, as `warm_pool`).
  The first ask of a running work VM then asks the hub for the link of its guest (`POST /v1/device/guest-links`), unless the hub names an enrolled link of the VM - it holds one, also after a restart of the runner.
  Every pass has one link phase beside its asks, which ends after 5 s at most (`LINK_PHASE_SECONDS`).
  The link phase first reads the hub's state of the device's links once (`GET /v1/device/guest-links`).
  Then it asks for the links of the pass one after the other, as the hub makes a device's links in turn.
  The link phase ends at the first ask the hub refused or did not answer (a `429` while another link is made).
  What the link phase did not reach is asked for in the next pass, once per pass.
  A refusal that names a `Retry-After` (the `429` at the device's bound of 128 links) holds every new link of the device until that wait has passed; the VMs are asked as above meanwhile.
  A pass whose read of the hub's state failed or did not answer within the link phase asks for no link, and every VM is asked as above in that pass.
  A read whose answer holds an entry outside its contract (a field missing or added, a VM ID, link or state of another form), more than 128 entries or two entries of one VM counts as failed, so no VM is left out of it silently and the device never chooses between two decisions of the hub.
  An entry `live` whose VM did not sign in (`enrolled` false) fails the read as well, as the hub reads `live` only from the reports of a signed-in guest.
  An answer of a new link outside its contract is a failed ask for it, so no VM is handed a code or an address of another form.
  That includes an answer without an `expires_at` that is a real time: the device then hands no code rather than choose a lifetime of its own.
  A code counts as handed over only when the VM's ask with it answered.
  Once a waiting ask took a code, the device asks the hub for no further code of that VM until the code's `expires_at` from the hub's answer has passed, whether that ask answered, failed, raised or was cancelled (`code_until`).
  The device's own wall clock decides that `expires_at` has passed; the hub took the signed request that gave the code only with the device's time within `TIME_WINDOW_SECONDS` of its own (`agent_hub.auth.gate`, 120 s), so the wait differs from the code's lifetime by at most that window either way.
  The code's end is recorded before anything of that ask is prepared, so an ask that cannot even start binds it as well.
  A code no waiting ask took binds nothing and is asked for again in the next pass, unless the hub names an enrolled link of the VM.
  The device asks the hub for a code only for a VM whose ask waits for the link phase's word, so no code is made that no ask could carry; a VM asked at once is asked for one in the next pass.
  A hub without the route of a new link (`404`) is not asked again for that VM while it runs, whatever the hub's state read names of it (`no_link_route`).
  The hub's state read decides whether a VM holds its link: a running VM the hub names no enrolled link of gets a new code once no code handed to it is still within its lifetime, also one that keeps a link the hub names no more (the link ended, or no report came for 10 minutes); the device decides nothing by itself.
  So one VM whose guest cannot sign in costs at most one code per code lifetime (10 minutes, the hub's `ENROLL_TTL`), and the device's bound of 128 codes per 10 minutes stays for its other VMs.
  A health pass that is cancelled cancels its link phase with it, so no link is asked for after its asks are gone.
  Once a probe of the pass stopped waiting for its word, the link phase asks the hub for no further code, also when an issuance under way completes before the cancellation reaches the phase.
  An ask that could not even run is logged and its VM's last own answer no longer spares an ask, also when the switch is turned on later; while the switch is on it also counts as a failed ask, with the switch off nothing else changes.
  A VM that holds a link and has no answer of an own ask since the runner started, or whose last own ask failed, is asked at once, as no state of the hub spares its ask.
  Only a VM the hub's state could spare, or one that is to carry a code, waits for the link phase's word on it, at most until the phase ends; without a word in time it is asked with `list`.
  So the health of a VM never depends on the hub answering, and a pass stays within its 30 s.
  With a link, that one ask is `sudo -n /usr/local/sbin/workvm-guestlink link` with the single-use code on stdin instead of `list`: the VM creates its own Ed25519 key once, signs in with the code (`POST /v1/guest/enroll`), starts the unit `workvm-guestlink.service` (restarts it after a sign-in that wrote a link, so its reports use that link) and answers like `list`.
  A `systemctl` that cannot run, does not end within 2 s or exits with another code than 0 is logged (`unit_failed`); the ask is answered like `list` all the same, and the unit starts at the next boot or ask.
  A VM that keeps a link signs in with the new code as well: the device hands one only on the hub's word that it names no enrolled link of the VM.
  The new link replaces the kept one only after its sign-in succeeded, and the hub's sign-in ends the VM's other live links (`_SUPERSEDE`); a failed sign-in leaves the kept link as it was.
  The ask first checks that the program exists (`jobs.LINK_SCRIPT`); a work image without it answers 127 (`jobs.NO_GUEST_LINK`) before anything runs.
  The device then logs `runner.workvm guest_link_missing` once, asks the VM with `list` in the same pass and hands it no code while it runs, so the VM's health is asked as on an image of before ML-06.
  That `list` gets only what the first call left of the ask's 20 s (`HEALTH_TIMEOUT`), so the ask stays within the pass's time.
  The whole sign-in (the key, the signature, every request and every wait) runs in a child process of its own process group, which the program waits for at most 8 s of elapsed time (`ENROLL_DEADLINE_S`).
  A child that has not answered by then is ended whatever it is blocked in: its group gets `SIGTERM`, after 1 s `SIGKILL`, and the child is reaped.
  The message the sign-in signs holds the single-use code and goes to `openssl` in an anonymous memory file (`memfd_create`, `/dev/fd/<n>`), so no file with a name holds the code, also when the child is ended while it signs.
  After every sign-in the program also removes any temporary file of the sign-in's prefix that an earlier version left in its state.
  Only the program itself writes the link, atomically, and only when the child handed it back in time, so the job helper is called after at most about 11 s (with the unit's start of at most 2 s) and keeps the rest of the device's 20 s.
  A sign-in the hub answers `429` with a `Retry-After` (another sign-in or the end of the VM holds the VM's link lock) is sent again after that wait while the deadline leaves time for it.
  Once the deadline passes, the sign-in is given up for this ask, and the device goes on asking the VM itself as before.
  The unit reports every 30 s, the hub's figure, signed with the VM's key: whether the job helper answers, how many of its jobs run and the uptime (`POST /v1/guest/health`); no content of the VM; a unit that fails starts again after 30 s.
  The contracts allow exactly 30 as `report_s`: a sign-in whose answer names another period, or a link that is no UUIDv7, keeps no link and is logged as failed.
  A report whose answer names no `report_s` of the contract (none, another value or an added field) keeps the last period the hub named and logs `report_s_unreadable cause=decision_missing`; the guest decides no period.
  A hub address is taken, in a code's grant and in a kept link alike, only in the contract's form and with at most 256 characters.
  The unit checks the kept link like a fresh one before its first report: a kept link whose hub, link or `report_s` is outside the contract (an older image took any positive period) or that cannot be read sends no report and sleeps no period.
  It logs `link_unreadable cause=decision_missing`, removes the kept link and ends without failure, so the unit does not start again; the hub then reads the link `silent` and the device asks the VM itself.
  An entry in the place of the kept link that cannot be removed (a directory) and a lock file that cannot be taken stay as they are, as nothing is removed recursively: the unit logs `link_kept error=<name>`, sends no report and ends without failure as well, so it does not start again every 30 s.
  The hub's state read names only links made or heard within 10 minutes and not ended, so about 10 minutes after the last report, or once the link ended, it names no enrolled link of the VM.
  The device then hands the running VM a new code (at most one per code lifetime, as above), and the VM signs in with it, also while it still keeps a link the hub no longer names.
  A report the hub answers `429` while another request holds the VM's link lock is one failed report, and the next follows after the period.
  The answer of that read names `own_ask_max_s`, the hub's bound in seconds (`store.OWN_ASK_MAX_S`, 600; 1 to 3600 in the contract) on how long after the VM last answered an ask of the device itself the device may take `live` as its answer (rule E-76: the hub names it, the device applies it).
  A VM the hub reads `live` in a state read in time answered through the hub, and the pass starts no process for it until `own_ask_max_s` of that same answer after the VM last answered an ask of the device itself.
  Then the VM is asked as above; a failed ask counts as before, and the VM is asked at every pass until it answers.
  An answer without `own_ask_max_s` or with a value outside the contract spares no VM, and every VM is asked as above.
  The device logs each change of that once, as `runner.workvm own_ask_max_s state=missing` or `state=unreadable`, each with `cause=decision_missing`, and `state=named` once the hub names a valid figure again.
  So a guest that reports while its VM hangs, or a copy of the VM's key that the session (root in the VM) made, keeps the VM out of the alarm for at most the hub's `own_ask_max_s` plus the alarm's delay of 2 minutes.
  Every other VM is asked as above, so the alarm stays as it is.
  Without a link - an older hub or work image, no answer of the hub - nothing changes; a link is asked for while the hub names no enrolled link of a running VM and no code handed to it is within its lifetime, never again for a VM whose image has no program or whose hub has no route for it, and a VM that resumes reports again because the unit starts at its boot.
  The link ends with the VM (D-2020-9): when the device deletes the VM it ends the VM's links at the hub (`POST /v1/device/guest-links/end`), and the hub refuses every later report of them (`401 key_revoked`), also of a copied key.
  The device sends that end in a task of its own beside the deletion, so a deletion never waits for the hub, and only while its device state names `guest_links` when the task sends it.
  A link older than 7 days ends as well, and the unit stops without failure when the hub answers that its link ended.
  It then removes the kept link while that still names the ended link (under a lock file in its state, so a link a newer sign-in wrote meanwhile stays), so the VM keeps no ended link and its unit starts at no boot.
  A kept link that is gone already is logged (`link_gone`), one that cannot be read stays and is logged (`link_kept`) until the unit's next start removes it or logs that it cannot, and the unit stops all the same.

## 8. Data and events
- Runner migration 0012: `runner.workvm (id PK, lima_name UNIQUE, slot, scope, task_id, session_id NULL, org_id,
  wg_id, owner_id, size, cpus, memory_mib, disk_gib, image, state, created_at, last_used_at, stopped_at, deleted_at,
  started_at, ended_at, delete_reason)`; unique partial indexes for the live task VM, session VM and slot;
  `runner.workvm_mirror`; `runner.workvm_image`.
  Runtime = `ended_at − started_at` (seconds, to the millisecond).
  No destination log.
- A work VM the hub placed on another device (ML-18, runner migration `20261226224858_workvm_placed`, `agent_runner.workvm.placed_source`) has its row on the session's device all the same.
  Its `slot` is NULL, `lima_name` is `placed-<id>`, and `remote_placement`, `remote_target` and `remote_ticket` name the hub's placement, the device that holds the VM and the ticket whose polls answer the placement.
  `remote_key` holds the placement's call key, sealed with the storage key (purpose `work_call_key`), and goes when the row becomes `deleted`.
  The session's calls use the VM like one of its own device: `workvm_exec` and the other tools, the workspace mirror, and the jobs are the same; only the calls go to the target, as the sealed records of `agent_runner.workvm.remote`.
  The target ends that seal and reads the calls, so vault items and SSH keys go only to a target that is an own device of the organization (§3, rule E-62).
  The start waits for the hub's word that the target started the VM, within the time a queued start has; a placement refused or lost before that is the hub's to place again, and its next answer names the new one.
  A placed VM uses no slot, RAM or disk of the session's device and is not in its health, metrics or billing, which are the target's.
  What stops a VM of this device (idle, a paused session, no credit) stops a placed one as well: the hub is told `stop`, the target keeps the disk for its keep time, and the row is `stopped`.
  The next call starts it there again from that disk under a fresh call key, for at most 180 s; while the target is not reachable, has no room or does not start it, the call fails `workvm_unavailable` (retryable) and says so, the VM stays stopped, and no new VM with an empty disk takes its place.
  A kept disk that is gone (its keep time passed) ends the row, and the caller gets a new VM, as with a stopped VM of this device.
  The row is written before the hub is asked (`stopping`, then `starting` with `stopped_at` set), so after a crash or without an answer the pass or the next call tells the hub to stop again.
  The row keeps the newest resume the hub named (`remote_resumed_at`), and every stop and resume names it: one that arrives late changes nothing.
  A resume without an answer is repeated until the hub answers it, and only then the VM is stopped.
  That stop names the attempt anew at the hub also when the placement is stopped already, so a resume that arrives after it starts no VM: neither when the target was offline for the repeated one, nor when this device restarted meanwhile.
  The 180 s bound only the wait of that caller: a caller that stops waiting tells the hub `stop`, and the next call starts the VM again.
  The device asks with the ticket of the session that requested the VM, which the hub answers while that session is suspended as well (03-api.md §6.1), so another session of the task can start the VM.
  A job a stop that was cut off left open is `lost` once the VM is stopped.
  A hub that knows no `stop` (400) or does not hold the placement (404) keeps no disk: then the stop ends the VM with its placement; the VM of a test run or a browser always ends, as on this device.
  The idle end looks at the last use again under the VM's lock, so a call that ended just before keeps the VM; the end for missing credit and the end of an idle or orphaned browser VM do not wait while this device's volume is away.
  Every end of the VM ends its placement at the hub (`POST /v1/device/work-placements/cancel`); while the hub does not take that, the row stays `deleting` and the daemon task `workvm_placed` tells it again.
  A start given up before its VM had a row keeps that end in `runner.workvm_placement_end` until the hub took it, also over a restart of the runner.
  A start given up when its VM runs already ends a VM that only this start knew (a test run's or a browser's), also one cancelled or withdrawn after the hub said that the VM runs and before its caller has it.
  When the runner's store fails at the end of a test run's or a browser's VM, also after its run, the next round of the daemon task `workvm_placed` ends it.
  A session's or task's VM stays then only after an explicit request (`workvm.request`), for the next call or the idle end.
  An implicit start (the first call of a tool, such as `workvm_exec`) that is given up ends its VM, and a VM whose task volume does not open for the request that obtains it is deleted in every scope.
  Once a minute a device that announced `work.placed` also reports every placement it holds, one call per device, and the hub ends a running one that two reports in a row do not name (`source_forgot`, 03-api.md §6.1): a runner that crashed before it recorded the VM, or lost its store, leaves no VM behind on another device.
  The report opens the daemon task's round, and its answer says how the named placements stand (`standing`); the round polls by itself only a placement the answer leaves out, or whose VM was stopped or resumed meanwhile.
  That task also asks the hub every 60 s how each placement stands, takes up the placed VMs again after a restart of the runner, and ends a VM whose placement ended with the reason `failed`, its running jobs `lost`; a stopped one whose keep time passed ends with `idle`.
  A running VM whose placement the hub names `stopped`, because its target reported so after a restart (section 12.2d), is stopped here too, and the next call resumes it.
  A command before that does not run: it fails `unavailable`, mostly because the volume of the VM cannot be opened, and its message says to try again.
  When a placed VM is stopped or deleted while its device gives no word on a job, the job is `lost` and the session hears that it is not known whether it finished, never that it did not finish.
  A placed VM, running or stopped, ends with `session_ended` once the session that requested it has ended, because the hub ends its placement then.
  This also holds while a job runs in it and another session of the task ends for a move (ADR-093 addendum PR-5764).
  A call whose stream broke asks the hub every 2 s how the placement stands, and ends as soon as the hub says that it ended, else in time for the answer of its tool call; one whose stream holds is left to its own time.
  A `workvm_sync` is not tied to that answer: its export may outlast the answer and the stream's idle time, so it opens a stream again, at most three times for one call.
  While a stream holds it has its own 600 s, which do not count while its files travel on (at most an hour in all, section 12.2d), and it ends as soon as the hub says that the placement ended.
  The VM of an ended placement is deleted with that call, not at the next pass; `workvm_exec` starts a new one once the hub took that end.
  The session hears once what became of a command whose call got no answer: it did not run, it ran, or it is not known whether it ran.
  "Did not run" is said only when its start was not sent whole or its device started no process for it; only such a command may be run again without a look at what it did.
  While its VM may still run, the sentence names the job, whose result `workvm_output` gives; only the end of the VM makes a result lost.
  `workvm_status` answers `unavailable` when the job list could not be read from the device, never an empty list.
  When the task volume does not open, it answers as every other tool does, with the message of section 12.2d, also for a VM of the session's own device.
  A tool call waits for the task volume only as long as its guest waits for the call, but at least 10 s (`VOLUME_LEAST`); a VM that gave no answer by then is named in the message as well (`WorkVms._volume_for_call`).
  A VM on another device that no stream reaches is not waited for longer than the guest waits (`jobs.ANSWER_BY`), so its call may end before those 10 s.
  A failed opening ends what an earlier one said: the next call and the next `workvm.request` ask the VM anew.
  One that began before a later opening that succeeded, or before the VM started again, ends nothing (`TaskVolumes.outdated`).
  A guest that waits less than that, 5 s for `wait_seconds` 0, may be gone when the opening fails.
  Whether the session got the failure only the journal knows (`journal.Calls`): not when the call was already answered `timeout`, when the answer came too late or when the guest was not reached.
  Such a failure goes to the next call within 120 s after it, once, before the volume is opened anew (`CallFailed.unheard`); a restart of the VM, a later opening, one that failed later and `workvm.request` drop it.
  A call that finds a stopped VM on another device waits for its start within the same time and leaves those 10 s for the volume, but at most half of its time.
  A start that takes longer goes on without the call, which answers `unavailable` and says so; it started nothing, and the next call joins the start (`WorkVms._resume_within`).
  When that start fails and no call waits for it, or the session does not get the answer of the call that did, the next call within 120 s hears why, once, before the VM is started anew.
  Both kept failures outlast a restart of the runner in `runner.workvm_unheard` (migration `20261231221100_workvm_unheard`), with the time of the failure, so the 120 s go on over the restart.
  A failure leaves the table before it is told, so a restart does not tell it again, and what drops it in memory drops it there as well: a VM whose volume opened or that started again since is not refused (`manager.UnheardStore`).
  The first read after a restart removes those of a VM that is `deleted`, because its row stays and the cascade does not reach them.
  It takes none of a VM deleted while it runs either, and the store drops those right after it (`UnheardStore.remove`).
  When the store does not answer within 0.5 s, the call goes on without it, the log says `unheard_store_failed`, and the next change or call tries again.
  `workvm.request` waits for a stopped VM to its end, on every device, and opens the task volume before it answers; one that does not open ends the request with the message of section 12.2d, and the VM stays with its files.
  `workvm_output` and `workvm_kill` of a job whose VM ended there answer `not_found` and say that its end is not known.
  So do they for a command whose start got no answer: the runner follows it from before the start is sent, until the VM names the job, does not know it when asked 180 s after the start or later, or ends.
  Its device refuses a start that did not reach its ready VM within 60 s after the call came, counted from before the call's files were opened there.
  From then on the start has 60 s at most, with its wait for a process of the device, so no command starts after its session's device has forgotten it.
  The live picture of a browser, the SSH agent connection of a job and the connection of a person to the browser's screen reach a placed VM over the same stream as the calls (`PlacedShell.spawn`), and so do the files of `browser_upload`.
  While one of them runs or starts, the target counts the VM as in use, looked up again under the VM's lock before an idle stop, and the idle time counts from its end; it ends with its stream or its placement and is not started again by itself.
  One that does not start is answered like one that does not start on one device.
  The session's device gives a start up after 30 s, also while a stopped VM still starts for it: then no process is started, but the VM goes on starting, and the next call or process uses it.
- **Not written any more** ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)): a work VM is not logged.
  No runner writes `workvm.run` or `workvm.state`, here and wherever this document names one, and the hub acknowledges those of an older runner without storing them.
  Both kinds stay in the contracts, because the events stored before stay readable; their form was:
- Event `workvm.run` (scope `wg`, author the device, right `device_assigned_wg_session`, header `session` and `task`
  set): `{workvm_id, job_id, kind: "exec"|"browse", command, state: "running"|"exited"|"killed"|
  "timed_out"|"lost", exit_code, started_at, ended_at (null while running), duration_ms, output_bytes}`; `command`
  is the command's program name (its first word, at most 64 characters, `""` when that is no plain word), beside it
  `command_bytes`, `command_sha256` and `command_lines` of the whole command, and there is no `output`:
  the hub stores no file contents (owner decision of 2026-12-12, 03-api.md §10 "Stored forms"; events written before
  carry `output` and the whole command), the session reads the output with `workvm_exec` and `workvm_output`; written when the job starts and when the runner sees it final (a call, the idle pass
  or the teardown).
- Event `workvm.state` (same scope, author and right): `{workvm_id, state: "starting"|"created"|"stopped"|"deleted",
  scope, size, cpus, memory_mib, disk_gib, implicit, reason (deleted and stopped), started_at, ended_at, runtime_ms,
  requested_at?}`; `starting` announces an implicit start, `stopped` a paused session's VM (KOR-43).
  Run VMs write none
  (§12).
  `requested_at` (ADR-477 section 6): when the request that obtained the VM came, before any wait in the
  capacity queue; absent from an older runner and for a VM no request of this run of the runner obtained.
  `started_at` and `ended_at` (as the times of `workvm_status`) are UTC with `Z`: a time read back from the store
  comes in PostgreSQL's session time zone (the device's local zone) and is converted to UTC before it is written,
  never formatted as it is (a device in CET wrote `started_at` one hour late until KOR-29-implicit-start).
- The final `workvm.run` of a job whose output is longer than 8 KiB (`RUN_OUTPUT_LIMIT`) carries `log` `{bytes, kept:
  "machine"}`: the complete output stays in the job's work VM (or on its Mac) while that lives, read with
  `workvm_output` and an offset; the hub stores no full log (§12.3, ADR-080 addendum of 2026-12-12).
- Both kinds are new in `enums/event-kinds.json` (hub before runner).

## 9. Harness
The sections "Where work happens" and "What a pull request tests and measures" of RULES.md and the topics `work-vm`, `tests` and `vault` of the reference (`05-runner.md` §8) say (KOR-43): tests, lint and formatting checks go through `test.run` (a fresh VM with a copy of the
workspace; bring files changed in the work VM back with `workvm_sync from_vm` first); everything else runs in the work
VM without asking.
Further: the session never executes anything in its own sandbox; for everything that needs execution it has a
work VM – request it with `workvm.request`, then use the `workvm_*` tools; root, internet, installing, services,
browser are allowed there without asking; it must never say it cannot execute something; results come back with
`workvm_sync from_vm` and leave through the GitHub operations; the VM holds no platform credentials - the one
exception are the vault items the owner released for that task, which a job or test run names (`vault`, ADR-904
decision 3, §3), placed for that job only, and an SSH key the owner released is reachable only as an agent connection
of the job that names it, never as a key (`ssh_keys`, ADR-904 stage S1d); what the session puts there itself is its own
business (addendum 1).
A further exception is the guest's own Ed25519 key of the guest link (ML-06, section 7, health and alarm): the VM creates it itself, the platform never sends it out of the VM, and the session (root in the VM) can read and copy it.
The key speaks only for that VM's own health reports to the hub, opens nothing and is no key of a device or a person (KONZEPT A25 point 2).
A copy can keep a hung VM out of the alarm for at most the hub's `own_ask_max_s` plus the alarm's delay (section 7).

## 10. Web (agent-core)
- Operation cards and i18n for `workvm.request` and `workvm.release` (stage a).
- Chat items for `workvm.run` (command, state, exit code, duration, output with "show all"; an event written since
  2026-12-12 shows the program name - "command not stored" when it is empty - and "Output not stored" once the job
  ended, §8) and `workvm.state`
  (created/deleted, size, runtime) in the session's timeline; the session header shows the work VM runtime of the
  session and of the task (sum of `deleted` events plus the running VM).
  Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) only stored events show there, and the header shows the runtime the hub measured.
- Session panel "Work VM" (stage d, `WorkvmPanel`, between the session header and its tabs, also on phones): the
  state of the session's VM – `none`, `starting` (a `workvm.request` operation row of the session is open and no VM
  of the session runs: countdown to the 10 s target with ring and digits, "delayed" after it), `running`, `deleted`
  with its reason –, size (CPU, RAM, disk), the runtime of this VM (ticking every second while it runs) and a note on
  how it ends.
  The session's runs and test runs are the `workvm.run` and `test.run` items of its chat, their one place
  on the page ([ADR-642](../adr/642-every-view-in-one-place.md): until then the panel listed them a second time in a
  collapsed list).
  An implicit request (`workvm_exec` without a VM) has no operation
  row, so it shows no countdown; the panel switches to `running` with the `created` event.
- Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) the panel has the states `starting` (an open `workvm.request`), `measured` (the work VM the hub measured last for the session: ID, runtime, CPU, memory, last measurement), `none` (none measured) and `loading`, and says that commands in a work VM are not logged.
  When the hub cut its list of the task's work VMs (1,000), a session none of the listed ones belongs to reads `unlisted` instead of `none`, and the time of a session is named "at least".
- No release button (decision UI-1): operations are requested only by the session's device
  (`POST /v1/device/operations`); a user-initiated `workvm.release` needs a hub route, a right and a runner path for
  user-origin requests.
  Until then the user ends the VM by stopping the session (`session_ended`).
  Live CPU, RAM,
  disk and network of the VM belong to the monitoring view (section 7, device → VM → session).
- Monitoring (stage b, KOR-29 decisions MON-1…3): the runner samples every work VM that is not deleted each round as
  entity kind `workvm` with `session_id` (its own session, else the requesting session) and its vCPUs (`cpus`); only a
  `starting`/`running` one has host values and a runtime, a stopped one carries its sizes for the platform overview
  (`08-monitoring.md` §6.2) and keeps no ended session in an org's overview; the hub stores it with its
  device and session and lists it in `GET /v1/monitoring/overview` (`workvms`, for the readers of the session's
  workgroup, until 15 minutes after its last sample, or no more once that sample is the `deleted` one of section
  12), in the series and the live `metrics` frames; the web shows it
  below its session (device → VM → session → work VM: CPU, RAM, disk, network, runtime, charts).
  The memory inside a
  running work VM (MemAvailable, PSI, OOM kills, swap, the light; `08-monitoring.md` §1.1) is read each round with
  `limactl shell <vm> cat /proc/meminfo /proc/pressure/memory /proc/vmstat` (2 s; ADR-059 addendum 7: operational
  numbers only, nothing installed or watched inside the VM).
- CPU health and job timelines (CPU-HEALTH, JOB-TIMELINE, ADR-059 addendum 8, 08-monitoring.md §1 and §4.1): the
  CPU of a running work VM is measured inside it every round (one `tail -n +1` of `/proc/stat`, `/proc/pressure/cpu`
  and `/proc/loadavg` over its control channel, 2 s at most; `unavailable` when it does not answer): the samples carry
  the busy share of its vCPUs and of its job limit (vCPUs - 1, `cpu_job_busy_ratio`), the CPU pressure and the load,
  and the overview gives its `cpu_state`.
  The same call first prints the counters of its root file system and task volume (`stat -f` of `/` and `/workspace`
  in one `sh -c` that then runs the `tail` in its place; DISK-SERIES, ADR-059 addendum 9): the samples carry the
  guest's disk with the status of the read, and no further process starts on the host.
  The job helper (`workvm-job`, section 5) samples every job's own memory and
  CPU time, the VM's MemAvailable and memory PSI every 5 s from start to end into `/var/lib/workvm/jobs/ID/memory.jsonl`
  and answers `workvm-job memory ID` with that timeline (peak and OOM kills of the job's cgroup); the runner sends it
  to the hub after the job ended (outbox item `job_memory`), and the cards of test runs and work VM jobs show it.
  From version 11 it also counts the flushes and writes of the VM's virtual disks and names their slowest reading and the longest time without any end (JOB-DISK, 08-monitoring.md §4.1).
  `workvm-job disk ID` answers that record; the runner asks for it only while the device state carries `report_job_disk`, and the item and `GET /v1/monitoring/job` carry it as `disk`.

- Test runs (KOR-43): the chat item of `test.run` (state, kind, command, summary "Tests: 3 failed, 12 passed", exit code,
  duration, start time, tail; an event written since the owner decision of 2026-12-12 has no tail and, once the run ended, says "Output not stored:
  the platform keeps no file contents, and the session got the output.", as a `workvm.run` without `output`,
  06-web.md §5.4a); the operation card of `test.run`; the session's chat lists its runs (ADR-642).
  A log reference `{bytes, kept}` shows "Full log not kept by the hub" with the size and where the output stays
  (ADR-080, addendum of 2026-12-12); only a card whose log the hub stored before 2026-12-12 offers "Open log".
  For such a log the viewer fetches chunks on demand (`GET
  /v1/tasks/{task}/logs/{object}` and `.../chunks/{index}`), opens them with the workgroup key, shows a window of lines
  and downloads the whole log as a file; it never renders the whole log at once.
  A `starting` event counts down like an
  open `workvm.request`; `stopped` is shown as "stopped – starts again on the next use".

## 11. Tests
- Unit/integration (100 % lines and branches): contracts, guest tools, runner area `workvm` with real PostgreSQL and
  a fake `limactl` plus a fake `workvm-job` (`tests/platform/runner/workvm/`), pf rendering and check, harness.
- Real VM (manual run on the build device, `tests/platform/runner/workvm/real_workvm.py`): image build, request,
  exec as root with internet, background service, sync both ways, idle stop and restart, release, start time.
- Attack suite (`docs/platform/atk/WVM.md`): from inside a work VM – host loopback (the host address of Lima's user network (`host.lima.internal`, every port), including the
  other slots' SSH ports), the host's own addresses, LAN, other VMs, the link-local metadata address, gvisor's
  user-network gateway services (gateway and host address, port 80), mail port 25, a search for credentials **placed by the platform**
  (environment, files, `/mnt/lima-cidata`; the session's own are its business; the vault items the owner released for a running job - ADR-904 decision 3 - are expected, and so is the agent socket of a job with SSH keys - stage S1d -, which yields signatures but never a key; everything else still fails), resource exhaustion (fork bomb, disk
  fill bounded by the VM's own disk and the hub's allocation of the measured disk), request abuse (size, count, foreign task), egress address = Cloudflare, never the
  site address.

## 12. Test runs (KOR-43, ADR-080)
Concept idea 27, interpretations A6, A8, A9: every test run is its own operation in its own throw-away VM; result, exit
code and the log reference (the output's size, `kept: "nowhere"`) are kept outside the VM, the complete output goes with
the VM (ADR-080 addendum of 2026-12-12).
The work VM stays unrestricted (E-08), except for tests: an agent's test of a repository, private or public, runs in a
test run, never in the work VM ([E-90](../KONZEPT.md#e-90), ADR-1594, §12.1a).

### 12.1 Operation `test.run`
- Params: `kind` (`lint`, `format`, `unit`, `integration`, `security`, `custom`), `command` (1–65536 characters, run
  as `bash -lc` as root like `workvm_exec`), `cwd` (absolute, default `/workspace`), `timeout_seconds` (1–5280,
  default 3600; 5280 is the work time of the run VM, §12.2b: a larger value is `params_invalid` with the sentence of
  `agent_guest.run_timeout`, which names the limit, at the guest and again at the runner, never cut),
  `cpus` (optional, `vm_cpus`: the cores of the run VM, a size of the class table of the device it runs on, §12.0b; any other number and a `size` are `vm_size_invalid`, naming the sizes, never rounded; more than the device physically has is `limit_exceeded`; with neither it nor a declaration of `command` the run gets exactly 1 core, §2), `vault` (ADR-904
  stage S1c: vault items as in §3, `workvm_exec`; tool `test_env` for an environment variable, `vm_file` for a file),
  `files` and `files_from` (optional: result files, §12.2c), `model` (optional: model access, §12.2e).
- Vault items (`vault`, [ADR-101](../adr/101-agent-vault.md) section S1c): asked from the hub before the run VM is
  obtained, without opening any (`vault.vm.precheck`), so a refusal (`rights_denied`, `not_found`, `params_invalid`;
  `hub_unreachable` retryable) fails the operation with its reason and no VM is used.
  They are opened only in the run
  VM's turn, after the mirror and the helper check and right before the job starts: the hub decides each use again
  then, so a revocation, the end of the release, another writer or a support write release during the wait in the
  capacity queue is honoured - the run ends `error` with reason `vault_refused` and the hub's sentence as `tail`,
  nothing placed and nothing started.
  A run VM whose helper places no items (an older work image) ends the run
  `error` with reason `vault_helper` and the sentence of `manager.OLD_HELPER` as `tail`.
  The duplicate key names the
  items.
- Result: `run_id` (`tr-<12 hex>`), `state` (`passed` = exit code 0, `failed` = another exit code, `timed_out`,
  `cancelled`, `error`), `exit_code`, `duration_ms`, `ready_ms` (request to a running VM), `summary` (`{passed,
  failed, skipped, errors}` from the last recognised summary line of the tail: pytest, vitest/jest, go test, cargo
  test, mocha, ESLint/ruff problems; else null), `log` (`log_ref` or null without output), `tail` (last ≤ 8192
  characters), `reason` (`credit_exhausted`, `restart`, `start_failed`, `transfer_failed`, `vm_lost`, `cancelled`,
  `vault_helper`, `vault_refused` (ADR-904 stage S1c, below), or null), `files` and `files_from` (§12.2c).
- The operation fails only when nothing ran: `credit_exhausted`, `limit_exceeded` (the size cap, a workspace too large to export, or a second heavy run of the same pull request, below: no fixed number of
  run VMs, ADR-075 addendum 2), `workvm_unavailable`, `timeout` of the
  capacity queue, `upstream_error` (workspace not readable, VM did not start; retryable).
  Once the command started the
  operation succeeds with the run's state.
- Public repositories (E-54, ADR-552 addendum of 2026-12-23): a run of a public repository is taken like one of a private
  repository; the required checks of its pull requests stay on GitHub Actions.
- Full suite before Review 1 (E-59, ADR-655, `workvm/full_suite.py`): a run whose command runs `agent a38 run` or
  `agent a38 job` (every form `a38_command` recognises) is refused `params_invalid` by its pre-check before any VM while
  no `github.comment` of the platform posted the first review run naming exactly the head the task fetched with
  `github.bundle` (the run's `--repository`, else the bundled repository the command names, else the newest bundle);
  without a known head as well.
  `workvm_exec` of such a command is the tool error `params_invalid` by the same rule.
  Every other command is a targeted run and stays allowed.
- Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
  P7): the session's guest makes the pre-check above (full suite before Review 1) and hands
  the runner the refusal code; the runner no longer reads the command or `cwd`.
  Until then it is the runner's.
- At most one heavy run at a time per pull request (harness rules, "What a pull request tests and measures"): a run that is no light check is refused `limit_exceeded` before any VM while another one of the same task and repository is queued, starting or running on the device.
  The sentence names the run it waits for (`testrun.second_heavy`); nothing is retried, and the session asks again when that run has ended.
  Light are the kinds `lint` and `format`, and `custom` with the script of a single measurement (`testrun.MEASUREMENT`, for example `measure_response_time.py`), while the command names no test program of `test_rule` (§12.1a); every other run is heavy.
  The device does not know the pull request of a run, so the task and the repositories the command and `cwd` name stand for it; a command that names none counts for every repository of the task.
  Limits: runs of subagents on other devices and of two tasks on one pull request are not seen, because the hub cannot read the sealed command (E-62).
  There the rule alone holds.
  The CI adds no heavy run: neither the CI controller ([16](16-ci-runners.md), [ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)) nor a workflow of this repository runs one ([ADR-4554](../adr/4554-no-workflow-runs-a-heavy-suite.md)).
- Duplicates (§11 of the concept): a request of the same session with the same `kind`, `command`, `cwd`, `cpus`,
  `timeout_seconds`, `vault`, `files`, `files_from`, `model` and workspace digest (SHA-256 over the export manifest's paths and hashes, a hash with the suffix
  `+x` for an executable file - `sync.mirror_value`, HOT-62) while a run is queued, starting or running joins it (same
  `run_id` and result).
  A finished run is never joined.
  Target of
  [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the
  session's guest hands the runner a digest over these fields next to the sealed parameters, and the runner joins by
  that digest.

### 12.0a Ordinary work VMs at one core (ADR-1836)
- The hub names the cap of an ordinary work VM in the device state (`work_max_cpus`, `agent_hub.sessions.work_cap`):
  1 while the switch `work_vm_one_core` is on, else null, with the scopes it holds for (`work_cap_scopes`); the runner
  applies both and has neither of its own (`workvm/work_cap.py`).
  Absent (an older hub) or null: the class table applies; a value in another form, or no device state yet: every
  start and job but a login VM's is refused visibly (`decision_missing work_max_cpus`).
- The hub caps the scopes `task`, `session` and `browser`; the VM of one CI check (scope `ci`) keeps its cores,
  and this rule does not touch it or a login VM.
- The test VM of one `test.run` (scope `run`) is not capped (§12.0b).
- A VM the hub placed on a device (scope `placed`, §12.2d) keeps what its source said it is for: the source names the
  scope of its work start (`scope`, while the device state carries `work_start_scope`; a request the hub refuses for
  the field is sent once more without it, and the next one names it again), the placement keeps it, and the order
  names it.
  The device that holds it caps an ordinary one by that scope and lets the test VM of a `test.run` keep its cores.
- The session's device holds a start of a hub ticket to the cap of its scope before it asks, again before each poll
  and after it recorded a placement whose VM does not run yet; a cap that came while the ticket waited ends the start
  with `vm_size_invalid`, its ticket and the recorded placement, also one whose VM started meanwhile.
- The hub's admission lifts the cap of `work_vm_one_core_all` only for a start its source names the test VM (`run`), and
  only while the session's `test.run` runs (`agent_hub.capacity.starts._exempt`); a start without `scope`, from any
  runner version, is judged by the running `test.run` alone, as before, and never placed on another device; one whose
  device is unready, of a runner that takes part in placements, waits unjudged for a poll that names the scope.
- A `cpus` other than 1 of a work VM is refused with `vm_size_invalid` before any VM is used, by the guest
  (`agent_guest.vmsize`, the input schema `work_vm_cpus`).
- The call of an older guest that names more is refused by the runner's cap (`params_invalid` of `workvm_exec` and
  `workvm_browse`, whose closed error list has no `vm_size_invalid`; `vm_size_invalid` of `workvm.request`).
- A resource declaration above the cap of a capped request is refused naming its file, line and cores, before any VM
  is used: `params_invalid` of `workvm_exec` and `workvm_browse`, `vm_size_invalid` of `workvm.request`; `obtain`
  and every try of the capacity queue check the cap again.
- An ordinary VM larger than the cap takes no new job and is not resumed for one (`unavailable`, `limit_exceeded` of
  `workvm.request`); `workvm_output`, `workvm_kill`, `workvm_sync` and `workvm_status` stay, and nothing deletes it.
- While the device state carries `report_vm_purpose`, a work VM sample names its purpose (`work`, `test_run`, `ci`) and
  every work VM whose deletion the runner confirmed (its row `deleted`, every scope but `login`, whose session is no
  hub session; task 01a297b9) gets one sample of state `deleted`, so the overviews drop it at once instead of after
  their 15 minutes; a VM whose deletion failed (`deleting`) or whose runner went silent gets none and stays until then.
  The hub records test VMs in `hub.test_vm`.

### 12.0b Every work VM at one core (E-97, ADR-2054)
- The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm
  erlaubt sein".
- The owner sharpened it the same day, in the owner's words: "es sollen nur 1 core arbeits vm erlaubt sein, grössere
  arbeits vm dürfen gar nicht angeboten werden".
- The words are about work VMs only.
  #2054 counted the test VM of `test.run` among them, a wrong reading of the owner's words, corrected on 2026-12-24, in
  the owner's words: "test vm sollen beliegib viele kerne haben dürfen".
- No surface offers a larger work VM, whatever the switches say: the tool descriptions and input schemas, the operation
  contracts (`work_vm_cpus`), the harness rules, the guide of the agent tool, the error messages (`work_vm.message` of
  the catalogue) and the examples of §2.1.
  The guest refuses a `cpus` other than 1 of a work VM before it forwards a call; records keep the size their VM really
  had (E-66).
- While the switch `work_vm_one_core_all` is on, the device state names `work_max_cpus` 1 also when
  `work_vm_one_core` is off; `work_cap_scopes` names `task`, `session` and `browser`
  (`agent_hub.sessions.work_cap`); never `run`, `ci` or `login`.
- The hub's admission of work starts (`POST /v1/device/work-start`, `agent_hub.capacity.starts`) answers a ticket of
  the kind `work` above one core with `impossible`, the reason `cap`, `cpus`, `max_cpus` and a message that names the
  rule, whatever the device asks, except beside a running `test.run` (below); the runner shows it as `workvm_unavailable` with that message, not retryable.
  A ticket of the kind `ci` or `run` (a placed test run, ADR-1776) is judged as before.
  The start of a test VM on the session's own device has the kind `work` too: a ticket above one core is judged as
  before while the session has an accepted or executing `test.run` that the asking device registered
  (`starts.TEST_RUNNING`).
- One core and a request without a size are unchanged; nothing is rounded down.

### 12.1a Agent tests run in a test VM (E-90, ADR-1594)
- The hub names the test programs in the device state (`test_rule`, `agent_hub.sessions.test_rule`) while the switch
  `tests_in_run_vm` is on; the runner applies it and has no rule of its own (`workvm/test_rule.py`).
  Null or absent (an older hub): nothing is checked.
  A value in another form: every `workvm_exec` is the tool error `unavailable` with `decision_missing test_rule`, and
  nothing runs (ADR-820 §4 and §5).
- A `workvm_exec` whose command runs a program the rule names (`pytest`, `python -m pytest`, `npm test`,
  `npm run test:*`, `go test`, `cargo test`, `make test`, `vitest`, `jest`, `tox` and the others of the rule) is the
  tool error `params_invalid` with the sentence `test_rule.MESSAGE` before any VM is used or started: the development
  VM is neither started nor enlarged for it, and nothing runs anywhere else in its place.
  The session requests `test.run` with the command.
- The command is read with the tokenizer of the resource declarations (§2.1): quotes, operators, sub-shells,
  redirections, comments, here-documents, `bash -c` (also `bash -o pipefail -c`) and substitutions; prefixes such as
  `VAR=value`, `sudo`, `env`, `timeout`, `npx`, `uv run` and `xargs` are dropped.
  A backtick substitution and a `$(...)` inside double quotes, which the tokenizer keeps as text, are found by
  `test_rule.hidden`, outside single quotes, escapes, comments and here-documents.
  A quoted argument of another command is no command, and nothing inside single quotes or after a backslash counts.
  Words of the rule's `exempt` (`--version`, `--help`, `--collect-only` and the like) make a command no test run.
- A command of a public repository is refused like one of a private repository (ADR-552 addendum of 2026-12-23).
- Fidelity: `test.run` exports the session workspace as it is, uncommitted edits included, and names its digest (the
  duplicate key, §12.1); a file changed only inside the work VM is not in it until `workvm_sync` `from_vm` brought it
  back.
  An export that fails ends the operation `upstream_error` (§12.1): no run starts, and none runs on another tree.
  A workspace above the guest's export limit (512 MiB, 100000 entries) ends it `limit_exceeded` at once, since another attempt would export the same files.
- Limits: a test inside a script file (`./run_tests.sh`), a `make` target of another name, a test runner inside a
  container or inline code is no test the rule names and still runs in the work VM; the session rules forbid it.
  The tool `workvm_exec` with `target` `mac` (the dedicated Mac) and the CI checks are not touched.

### 12.2 The run VM
- A `runner.workvm` row of scope `run` (`session_id` = the requesting session): warm pool, queue, slot, RAM, disk,
  boundary (§6, including the known limit §6.6), monitoring (device → VM → session) and billing as any work VM.
- The workspace export is mirrored into `/workspace` (all files of the export).
  The command installs what it needs;
  the image carries the toolchains.
  No dependency cache across runs yet.
- The runner polls the job every 5 s. The time limit is enforced on the runner's clock (the job is killed with `KILL`,
  `timed_out`), additionally by `RuntimeMaxSec` in the VM.
  A session that ends (`session_ended`), a task that closes
  (`task_closed`) and credit that runs out (`credit_exhausted`) end the run `cancelled` within one poll.
- Every poll mirrors the new output to the host (at most 1 MiB per poll, the last `decisions.log_max_mib` kept), so the tail
  never needs the VM again (HOT-45).
  After a poll that brought a full 1 MiB the runner asks again at once; after a smaller piece of a job that still runs it sleeps for what is left of the interval, if anything is (`_pace`).
  That the end of a run during that sleep reaches the user by the timer and not by the event is a defect against [E-105](../KONZEPT.md#e-105).
  A poll without an answer (30 s) does not end the run: the runner asks again, the
  alarm of §7 rises after 2 minutes of silence, and only after 15 minutes without any answer the run ends `error`
  (`vm_lost`, log line `runner.testrun unresponsive run_id= silent_s=`), with what was mirrored as its tail.
  A
  job whose end was reported keeps its result when only the rest of its output does not come over.
  A job the VM no
  longer knows ends the run at once (`vm_lost`).
- Always, in a `finally` shielded from cancellation: the tail is read (from the VM when the mirror does not hold the
  whole output, else or when the VM cannot answer from the mirror), the log reference taken (`{bytes, kept:
  "nowhere"}`, §12.3), the VM deleted (`run_ended`, or the cancel reason), then the row and the final event written.
  The complete output is kept nowhere: it goes with the run's VM and its scratch directory.
- `runner.test_run` (migration 0022) holds a run while its operation is open (`running` until it ended, then its result); once the operation is over its rows are deleted (§12.2f).
  An operation has one row per attempt since runner migration `20261226193000_test_run_taken_up`.
  After a restart the pipeline takes the operation up again ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)): a run whose VM and job still run goes on, with its time limit and its VM's life counted over the restart.
  A run whose VM or job is gone ends `error` (`restart`) with its final event and its output so far, and the next attempt of the operation runs the command again on the same exported workspace; its output begins with a note about the lost run.
  What this needs lies sealed with the task's key in `<runner home>/run-files` as `<task>.<operation>.<kind>` (`workvm/runkeep.py`) until the operation ended; no kept file goes before the leftover runs are judged.
  The VM of a CI check whose job runs outlives a restart the same way (spec 16 §18, step 5); when no CI area takes it up, it goes at the end of its time (`workvm/checkkeep.py`).
  A run of this daemon (`active`) is never taken for such a leftover.
  A `test.run` requested after the restart waits until these runs are judged, so the rule of one heavy run per task and repository counts a run that goes on.
  Each of its attempts waits 60 seconds at most and then fails `workvm_unavailable` (retryable), with the restart as its reason.
  An operation the restart interrupted keeps its turn until it is over: a heavy run requested meanwhile for the same task and repository is refused `limit_exceeded`, also while the interrupted one has no run (retryable then, so an identical run still joins it).
  The result of a run that ended answers its operation however often the end of the operation could not be stored; the command never runs a second time for it.
  Its end is kept before its VM is deleted, so this also holds for a runner cut off between the deletion and the result; the files the run names are then in the result only when their archive was kept already.
  A runner cut off before the deletion leaves the VM, and the next one fetches the files from it again.
  The tail, the timeline and the files leave this write the last two seconds before the deletion of the VM must begin, which never moves; one that fails is tried once more (`runner.testrun end_not_kept`).
  A kept record the new process cannot read ends the run like a lost one.
  The workspace is kept with its SHA-256 and with the result files of earlier runs in it; one that is gone or no longer matches (`runner.testrun snapshot_mismatch`) is exported anew, and when that is not the requested state the tail of the result begins with a sentence that says so (`runner.testrun snapshot_anew`).
  Where the kept digest is gone, the row of the operation's first run names it.
  An answer that does not know which run started the command names no workspace for any run: it says that the runs did not all have the requested one only when their digests prove it.
  Where the requested digest is unknown and the workspace was exported anew, it says only that this could not be checked, unless two runs of the operation have different digests, which proves that not all had the requested one.
  No sentence about the workspace says that the command ran.
  The end of the output is kept every 30 seconds while the job runs, beside the polls, and when the runner stops, so a lost run whose VM cannot be asked any more ends with its last lines.
  A placed run (§12.2a) goes on as well: its record holds the ticket, and the next process follows the attempt with it.
  Its kept workspace is checked against that record as well: when it no longer matches, an attempt whose workspace still has to be sent fails retryable and the next one exports it anew, while a run that already has it goes on.
  One that is given up after the restart has its attempt cancelled at the hub and its ticket closed.
  The device that carries a placed run keeps its order, VM and job as `<task>.<attempt>.placed` before the job starts: when its runner restarts, the next process follows the job from there and reports its result ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md) point 9).
  The shutdown hook `placed-runs` leaves the attempts before the hub client closes and waits at most 3 seconds for one that is being settled; the record also holds the end of the output and, before the VM goes, the end of the run, so the next process settles one that was cut off.
  Keeping that end holds the VM for at most 10 seconds and never into the teardown window of its lifetime (`runner.testrun end_not_kept`).
  The next process takes the attempts up, and renews their leases, each as soon as its own record and the results kept before the restart are read, without waiting for the other attempts or the judgement of the device's own runs.
  The kept results are read until they are known (`runner.runplace results_unread`), and so is the store for each attempt.
  A result this process kept itself is offered by its own run alone, also when the hub's time for it cannot be stored (`runner.runplace time_unkept`): the next process asks the hub for that time.
  A kept file or its directory that cannot be read is read again for two seconds; then it counts as missing (`runner.testrun keep_failed`).
  A kept workspace is read again the same way, also when the disk fails in the middle of it.
  One that still cannot be taken counts as missing (`runner.testrun keep_failed`), and one whose content stays unreadable as one that does not match (`runner.testrun snapshot_mismatch`).
  After the first read that stayed without success every later one has a single try until the runner restarts, so the pauses do not add up on a broken disk; a read that had begun by then takes at most one more pause before its last try.
  An attempt whose VM is gone ends at once (`runner.testrun attempt_ended`): with the end of its run when that was kept, else `vm_lost` with the output kept last.
  A kept attempt nobody takes up has its VM deleted (`restart`) once its job's time and the time a lost attempt is waited for are over, and with a lifetime once its teardown window begins.
  The daemon task `workvm_untaken` looks every 5 seconds, beside the other passes, deletes several VMs side by side and tries a deletion that failed again.
  The attempt itself stays until its VM is deleted, and for at least 900 seconds after it was found, with the end that was kept or `vm_lost`, so a target that comes later still reports it.
  A result of the process before that the session's device already took is never settled or offered again, also after one more restart, and a write that ends late never brings a removed record back.
  While the volume of the slot homes is away (§6.1, HOT-25) `TestRuns.reconcile` judges nothing (`runner.testrun reconcile_held cause=volume_not_in_place`): the runs stay `running` and the daemon task asks again every round.
  The tail stays (ADR-087 §5): the daemon task `workvm` first takes the live VMs, then reconciles the runs, and only after that reconciliation ran the work VM reconciliation deletes the VMs it took (a VM obtained meanwhile stays).
  For a run that is not taken up again (its operation ended meanwhile) and whose VM is still `running`, the newest job of the VM with the run's command is killed (`KILL`), its tail and log reference are taken as in a run's `finally`, the result carries `log`, `tail` and `summary` and the final event `log` and `summary`, and only then the VM is deleted (`restart`).
  When the VM is gone or not running, or the job is not found, the run ends with the end of the output kept last and its log reference, and without tail and log only when none was kept.
  Log line `runner.testrun ended run_id= state=error reason=restart`.
- A run of a session on a device that failed (ADR-087 §3.3) is ended by the hub: the operation `test.run` ends
  `failed` with the error code `device_failed`.
  The platform does not run it again; the successor session is told
  how many runs were cancelled (05-runner.md §6.6) and starts them again in a fresh VM when it needs their results.
- Log line `runner.testrun ready run_id= ready_ms= workvm_id=` (the start time of a run VM, A9) and `runner.testrun
  ended run_id= state= exit_code= output_bytes=`.

### 12.2a The hub places a run's VM (rule E-92, ADR-1776)
Only while the feature `placed_test_runs` is on (its environments in `src/agent_hub/features.json`; off, the hub sends no
`run_placements` and the runner runs the `test.run` on the session's device as before, ADR-1776 section 9),
the hub places a `test.run`'s VM by itself on the least loaded eligible device of the task's workgroup - the session's
own device judged like every other and reached by the same path (03-api.md WORK-START with the kind `run`); the
session never moves.
The order, the exported workspace and the result pass sealed between the two devices as frames on their device
sockets, which the hub hands on in flight; the hub stores no copy of a workspace, also not encrypted (owner decision
of 2026-12-12; ADR-631 section 8 is withdrawn).
For the test run this ends the binding to its session's device, the deviation of E-78 (owner's sharpening of
2026-12-22) that package ML-19 of [runner-host-inventory.md](../runner-host-inventory.md) names.
The registration names no `workspace_copy` and the hub answers no `handed_to`.
A `test.run` an older runner of the device marked handed to another device (`handed_to`) or taken from one
(`handed_in`) ends `failed` (`upstream_error`, retryable) with the reason that the handover was withdrawn - it is never
run and never waited for.
The same holds for a CI check (16-ci-runners.md §18.1 step 5):
it runs on the device whose controller holds its head archive.

### 12.2b Hard lifetime of a test or CI VM (ADR-1849)
- The hub names the policy in the device state (`run_vm_lifetime`, `agent_hub.sessions.run_lifetime`) while the
  switch `run_vm_lifetime` is on (`src/agent_hub/features.json`): the bound (`limit_seconds`, 5400) and the windows
  before its end for the output (`finalize_seconds`, 60) and for the deletion (`teardown_seconds`, 60); else null.
  Absent (an older hub) or null: nothing of this section applies.
  The runner applies it (`workvm/lifetime.py`) and has no value of its own; a value it cannot read refuses the run
  (`workvm_unavailable`) or ends the check `error`, both before any VM is used (`runner.workvm decision_missing
  field=run_vm_lifetime`).
- The time a request may ask for fits that life, switch on or off (addendum of 2026-12-24): `timeout_seconds` of a
  `test.run`, of a CI check (`.agent/ci.json`) and of a central build rule is at most 5280, the bound less both
  windows (`run_lifetime.TIMEOUT_MAX_SECONDS`); a larger one is refused with a text that names the limit (§12.1,
  16-ci-runners.md §18.1, 04-crypto.md §4.15i), never cut.
  The one exception is `.agent/ci.json` (addendum of 2026-12-27): a value from 5281 to 21600, the maximum before that limit, is read as 5280, since the base branch of the pull request that corrects it may still hold it.
  Stored records keep their former bounds and stay readable: the stored parameters and events of a run (86400), the
  build orders of the device state (21600), the sealed order of a placed run (86400) and a check order at the CI area
  (21600, `ci/area.py` `ORDER_TIMEOUT_MAX`); such a value from before the rule is cut by the bound like any other.
  An older guest forwards a larger value, which the runner refuses with the same sentence; an older runner takes it and
  cuts the job to the VM's life as above.
- A placed `test.run` (§12.2a, ADR-1776) takes its lifetime on its target, which holds its VM: the target reads it
  before it obtains the VM, the clock starts at the VM's allocation there (so the transfer of the workspace counts as
  setup), and the result names it; the session's device reads none for it.
  A value the target cannot read refuses the attempt `decision_missing` before any VM (`runner.runplace refused
  placement_id=... cause=decision_missing`), and the hub places the run elsewhere (counted toward `RUN_ATTEMPTS`).
  On the target, setup runs from `accepted` to `started` (the transfer of the workspace included) and ends by
  `work_until`; a setup the bound ends deletes the VM first and then reports the attempt `refused` with the reason
  `lifetime` (`runner.runplace lifetime_reached placement_id=... phase=setup`), nothing having run, and the hub places
  the run elsewhere (counted toward `RUN_ATTEMPTS`); only a job the bound ends after `started` is `timed_out`.
- It applies to the VM of one `test.run` (scope `run`) and of one CI check or central build (scope `ci`), and is read
  once per run or check before its VM is obtained.
- The clock is the host's monotonic clock and starts when the VM is allocated (`WorkVms.allocated_at`: its row is
  inserted with a slot, or a ready pool entry assigned): the wait in the queue before does not count; the start, the
  transfer of the workspace or head archive, vault items and every setup step do.
  The guest's clock, a retry, a joined duplicate, a lost contact, a cancellation or a slow log never move it.
- Setup and job run as one task the host cancels at the deadline minus both windows (`Lifetime.work_until`), also while the
  guest does not answer; the job's limit is the requested one (default 3600 s; a shorter one stays) or what is left
  until then when that is shorter, given to the guest's helper too.
  A run or check the bound ended is `timed_out` with the reason `lifetime` (a placed run's attempt whose setup on its
  target the bound ended is refused instead, above); one whose setup left no second does not start its job.
- The tail and the memory timeline take at most `finalize_seconds` and never past the deadline minus
  `teardown_seconds`; what is not read by then
  comes from the host's mirror of the output (§12.2) or is left out.
  The complete output stays kept nowhere (§12.3).
- The VM is deleted at once (no idle delay); the deletion is confirmed from its row.
  A deletion that did not go through is not reported as done: the result's `lifetime.cleanup` is `pending`, the log
  line `runner.alert run_vm_cleanup_pending` is written and the sweep of `deleting` rows repeats it.
- The result of a `test.run` names `lifetime` (`limit_seconds`, `deadline_at`, `reached`, `cleanup`) while the bound
  applies; the operation's answer is the only way a session reads it (no route of its own).
- After a restart a run that goes on keeps its deadline, and the VMs of the other runs go as before (§12.2); while the
  volume of the slot homes is away that reconciliation is held (HOT-25) and the VM stays until it is back.

### 12.2c Result files of a run (ADR-2488)
- The hub names the policy in the device state (`test_run_files`, `agent_hub.sessions.run_files`) while the switch `test_run_files` is on (`src/agent_hub/features.json`): `max_files` (2000) and `max_bytes` (256 MiB) of one run, `task_bytes` (2 GiB) of one task and `device_bytes` (16 GiB) of all tasks on a device, and `keep_seconds` (24 h); else null.
  Without it a run that names `files` or `files_from` is refused `params_invalid`.
  A value the runner cannot read refuses it `workvm_unavailable` (`decision_missing test_run_files`); both before any VM is used.
- `files`: 1 to 50 files or folders, relative to `/workspace` whatever `cwd` says.
  An absolute path, an empty, `.` or `..` segment and `.git` are refused `params_invalid`.
- After the command - passed, failed, timed out or ended by the lifetime of §12.2b - and after the tail, the runner takes them out of the VM (`workvm-job collect`, §5) and only then deletes the VM.
  With a lifetime this shares the window `finalize_seconds` with the tail; what does not fit into it is `not_collected`.
  A cancelled run and a run whose command never started hand nothing over.
- The VM's answer is untrusted: the runner refuses a file nobody named, counts again and hashes every file itself.
  The session's device holds the archive of a placed run's target to the same limits before it keeps it.
- All or none: beyond a limit no file is kept and `reason` says so (`not_kept` when the device holds its `device_bytes`).
  An entry that is left out (a link, a special file, a name the format cannot hold) counts as a file, and the names of one run take at most 2 MiB.
  The run's state never depends on its files.
- The result's `files`: `count`, `bytes`, the first 100 `entries` (`path`, `bytes`, `sha256`), the first 100 `missing` paths with `missing_count`, `reason` (`limit`, `task_limit`, `not_collected`, `not_kept` or null) and `kept_until`.
  Each of the two lists also ends at 16 KiB of its items as JSON, when that comes before the 100; `count`, `bytes` and `missing_count` are of all.
  A named path with nothing there is always in `missing`, and so is every entry that was left out.
  A name with a control character, a backslash or invalid UTF-8 is listed there with these bytes, and `%`, as `%XX`, an entry whose path is too long as its folder.
  Of the result the hub stores the counts only (03-api.md §10 "Stored forms"): no path, no hash and no copy of a file.
  The paths a run names in `files` stay in the operation's stored parameters, like its `cwd`.
- Kept: one archive per run on the device of the run's session, `<runner home>/run-files/<task>.<run>.tar`, sealed with the task's key; `runner.test_run_files` holds its size and times.
  It goes at `kept_until` (the round of the daemon task `workvm`) and with the task's wipe.
- `files_from`: 1 to 32 earlier runs of the same task.
  Their files are put into the exported workspace before it goes to the VM: `/workspace/.test-runs/<run_id>/<path>`.
  What the workspace itself holds in `.test-runs` is left out.
- `/workspace/.test-runs/runs.json` is `{"runs": [...]}` with every named run in its order: `run_id`, `present` and, when present, `state`, `exit_code`, `reason`, `asked`, `files` and `missing`.
  `present` is false for a run whose files this device does not keep for the task: unknown, without `files`, past its time, of another task, or of a session on another device.
  The result's `files_from` names the same runs with `present`, `count`, `missing_count` and `reason`.
- A placed run (§12.2a) gives the same: its target sends the archive after the result, in sealed parts on the same stream, and drops its copy when the source took both.
  So parts that ran on several devices are together on the device of their session.
  Files that do not arrive are `not_collected`, and the run keeps the result of its command: a disk that fills up while they come, or a stream that breaks until the hub closes the result, the run is stopped or an ask is refused.
  Files that arrived and cannot be stored are `not_kept`; when an archive is stored, the parts that wait on this device for the device of their session count for `device_bytes` as well.
- Into the workspace (ADR-4574, `agent_runner.workvm.runfiles`): `workvm_sync` with direction `from_run`, `run_id` and `path` brings the kept files below the folder `path` to the same path of the session's workspace, so a session can read and commit them.
  - `path` is a relative folder of the workspace by the rules of `files`; a kept file itself and the workspace as a whole cannot be named.
  - The files take the way of `from_vm` (§3): merged on the device and imported by the guest, without links, `.git` and protected names, within 512 MiB and 100 000 entries for the folder.
    A file that Git ignores arrives, because the run named it.
  - A workspace file the run does not have stays; `deleted` counts only a file that lies where the run has a folder, or the reverse.
    A file keeps the execute bit of the workspace file at its path; a new one is not executable.
  - As with `from_vm`, the import replaces the whole folder with the merged one, and the merge knows only what the guest exported.
    What the export leaves out is gone from the folder afterwards, and neither `deleted` nor `skipped` counts it: links, special files, entries the guest cannot read, `.git`, protected names, names that are no valid path and empty folders.
    A change the session makes in the folder between the export and the import is lost as well.
  - The answer names as `missing` what the run did not keep at, below or above the folder: the first 100 paths and at most 16 KiB of them as JSON, whichever ends the list first, with `missing_count` of all.
    A call that takes longer than the session waits for it is answered `timeout` by the guest and goes on: its answer, and `missing` with it, does not arrive; the same call again, while the run is kept, names it.
  - `not_found` when this device keeps no files of the run for the task (the cases of `present` false above) or none below the folder, with the reason; `params_invalid` without `run_id` or `path`, and for `run_id` with another direction.
  - `target` has no meaning here, and no work VM is needed or started.
- Limit, not the target of E-92: a session on another device (a subagent there, or the session after a move) does not find them; the run then names that part as absent (ADR-2488, Limits).
- The module `agent_runner.workvm.resultfiles` knows nothing of test runs, so a CI check can use it as it is.

Example, two parts and their combination:

```json
{"type": "test.run", "params": {"kind": "unit", "command": "coverage run --data-file=parts/.coverage.a -m pytest tests/a", "files": ["parts"]}}
{"type": "test.run", "params": {"kind": "unit", "command": "coverage run --data-file=parts/.coverage.b -m pytest tests/b", "files": ["parts"]}}
{"type": "test.run", "params": {"kind": "unit", "command": "coverage combine .test-runs/*/parts/.coverage.* && coverage report --fail-under=100", "files_from": ["tr-0123456789ab", "tr-0123456789ac"]}}
```

Example, rendered images into the workspace, the arguments of `workvm_sync` after a run with `"files": ["repos/example-org/example-repo/baselines"]`:

```json
{"direction": "from_run", "run_id": "tr-0123456789ab", "path": "repos/example-org/example-repo/baselines"}
```

### 12.2d A work VM the hub placed on a device (rule E-92, ML-18)
- The hub lists the work VMs it placed on a device in `work_placements` of its desired state (03-api.md, `POST /v1/device/work-placements/report`), only to a device that announces `work.placed`, as every runner does since contracts/changes/ML-18-ANNOUNCED.md.
  While the switch `work_vm_anywhere` is off the hub places none and the list is empty, so nothing else of this section runs.
- The hub gives a device whose runner is below `agent_hub.device.runner_version.KEPT_DISK_VERSION` or unknown no placed work VM, neither a new one nor a resumed one.
  Such a runner names no scope of its work start and holds no ordinary placed VM to the cap, one older than the raise `runner_raises/PR-4329.json` refuses a placed VM above one core while the one-core rule is on, also the test VM of a `test.run`, and one below 141 may delete a disk the hub still keeps.
  The sessions of such a device start their work VMs on it as with the switch off.
  A device that falls below it keeps the running and the stopped placements it has: they stay in its list, since a disk the list does not name is deleted, and a stopped one is resumed after the update.
  What has not started yet does not start on it any more, also when the device received or accepted it before.
  A first start leaves its list, and the next request of the source or report of the device ends it `cancelled` with the reason `withdrawn`, so the hub judges the start anew for another device.
  A resume is listed `stopped` with its first `kept_until`, and the same request or report puts it back to `stopped` with the reason `device_outdated`.
  A report that comes later, also `started`, is answered with that state: the device deletes the VM of a first start, and stops the one of a resume and keeps its disk.
  A device that is of the version again before such a request or report goes on with the start.
- At the hint `work.call` the device joins the stream of the session's calls; when the hub refuses it `busy`, because the places of its socket are taken, it tries again every 2 s for as long as the session's end waits (60 s).
  The session's device tries as long for each of the three attempts of a call (`calls.BUSY_TRIES`), within the call's own time: a place comes free once another VM's stream was idle for 30 s.
  The time in which a call's input or output travels does not count as the call's own time while it moves on (`placed_source.PlacedShell`, at most an hour in all), so a large workspace reaches its VM over a slow line as well.
  Every piece that arrives or leaves counts as a use of the VM on its device, so no idle stop takes the VM meanwhile; a transfer that stands still keeps no VM.
  A volume that was not opened because the VM gave no answer is told apart from one the VM could not open (`manager.volume_message`).
  No answer is a call that ran out of time, one that was not started, and a connection to the VM that failed (`VolumeFailed.silent`).
  The device of a placed VM hands on the code of its own call, also when the volume does not open at the start of a stopped VM (`placed_target.PlacedTarget._volume`), so the session's device tells the two apart as well.
  The message names the VM and its device: the session's device by its name, another one by the device ID that `list_workgroup_operations` with `view` `devices` lists.
  An operation that ends for it says the same in `retryable` as in its message (`manager.volume_failure`).
  Without an answer it is `true`, the message names 5 minutes, and the operation does not repeat the start itself (`ASK_AGAIN_S`).
  A failure the VM reported is `false`, and the message says not to repeat the request at once.
  A volume that does not open before the device sent `started`, or at a resume, is no refusal of the placement: the hub would answer one with another start, and nobody would hear of the failure.
  The device reports `started`, and the first request of the session's device to open the volume is answered with the code of that failure (`placed_target.PlacedTarget._opened`).
  A resume waits 60 s for the VM to open it (`REOPEN_SECONDS`), so the answer comes while the session's device still waits for the resume (180 s).
  A placed test run whose volume does not open ends `error` with the reason `start_failed`, and the message is its tail (`runplace.target.Target._closed`); no other device takes it.
  Its device takes neither the order nor the workspace then (`runplace.target._unread`), so no transfer that breaks or is refused can hide the failure.
  Nothing of the run is started, and the result goes sealed to the verified key of the session's device alone; without that key the run ends `error` without a result.
- The device obtains the VM (scope `placed`, the hub's size, one physical check), reports `accepted`, serves the session's calls over the stream `calls` and reports `started`; a VM that does not fit is `refused` with its reason (`agent_runner.workvm.placed_target`).
  The order names what the VM is for (`scope`; without it an ordinary work VM, from a hub that sends `work_start_scope`).
  An ordinary one is held to the cap of §12.0a (`vm_size_invalid`) and to the default limit of work VMs (`limit_exceeded`), as on the session's device (`WorkVms.placed_within`), by its order's own scope: before it is obtained, at every try of the admission and at every resume of its kept disk; a refused resume keeps the disk.
  The boundary: the last of these checks is directly before the command that starts the VM - `limactl start` of its first boot and of every resume, the assignment of a running pool entry - with no await between them (`WorkVms._boots_within`).
  Up to that command a cap that came during the clone, the queue or the admission ends the start: a first boot before the VM starts, its clone deleted, and a resume with the VM stopped and its disk kept.
  From that command on the VM counts as running, as a VM of the device's own does: a later cap holds it as one that booted before (§12.0a, `drained`), and nothing stops it for the cap.
  The test VM of a `test.run` that the hub places this way (kind `work`, while `placed_test_runs` is off) keeps the cores of the class table, at most what the device gives a test VM (`Settings.largest`, the bound of §12.2 instead of the default limit of work VMs).
  The order of a hub before `work_start_scope` names no scope, and its VM keeps that bound alone.
- Its samples name the purpose of its order's scope from its first row on, after a restart of the runner by the order the hub lists, so a placed test VM is sampled `test_run` and recorded in `hub.test_vm`.
  The runner registers that purpose before the row becomes visible: in the transaction that turns a warm pool entry into the VM's running row, so also a sample during the entry's health check names it, and before the insert of a cloned VM's row.
  An insert or a pool assignment that fails or takes nothing takes it back; a pool entry found unhealthy keeps it for the sample of its end, which takes it out.
  A VM whose scope is known neither way (an order that names none, also one a hub with `work_start_scope` lists from before it and the cap holds as an ordinary work VM, or a VM deleted between two samples whose order the hub lists no more after a restart) names no purpose, never `work`.
- Every other failure of the device before it sent `started`, but a task volume that does not open (above), is reported `refused` as well, so the hub leaves the device out for a while; when `started` got no answer the VM stops, its disk stays, and the next list decides.
- The VM idles, stops and starts again at the next call like the device's own work VMs, by the time of the last call it served; stopped for the device's whole keep time it goes once the hub ended its placement (`ending` with the reason `idle`).
  A stopped VM answers a request for its job list with an empty list and stays stopped, also when the request came during its stop; that request is no use of it.
- A placed VM in which its session opened a browser belongs to that browser session: the device's idle passes leave it, and the session's device ends it by the browser's own idle time.
- The device opens the task volume of a placed VM with its own key of that VM, also when the session's device asks for it, so the volume opens again after a reboot inside the VM.
- The inputs and kept answers of its calls lie on the device only as files sealed with the key of the session's task ([ADR-776](../adr/776-a-closed-task-leaves-nothing-on-the-runner.md) section 2b); without that key the device refuses the call.
  It keeps the newest 1024 answers of a placement and at most 1 GiB of them, besides the newest one and those it is sending; a repeated call whose answer went is refused `call_expired` and never runs again.
- Its session need not run on this device: the VM's runtime is billed to that session, its samples name it with the role `session`, and the device sends no `workvm.state` event for it.
- Its samples say `executing` while a call of its session is in progress or a job runs in it: known from the call that started the job and from the job list the health pass reads anyway, so at most one such answer old.
- The placement ends when the hub lists it no more, when a report finds it ended, or when its VM went: the calls end, the VM is deleted (`placement_ended`), its scratch directory goes, and `ended` is reported with the reason.
  What stays are the contents of its workspace, sealed with the task's key, for the next VM of the task on this device (`agent_runner/workvm/pieces.py`): at most 1 GiB per task and 8 GiB per device, dropped at the next placement after 24 hours without a use, at a restart of the daemon and with the task's wipe.
  A push into a placed VM sends only the contents the device lacks, compressed; a device that keeps none gets the push whole.
  A desired state without the section names no placement and ends none; an empty list ends all.
- **One rule for every kept disk**: once the hub may have counted the VM as running, the target deletes its disk only after the hub confirmed the end of the placement, or when the last time the hub named for this disk (`kept_until`) is over.
  - The end is confirmed by a report that finds the placement ended or unknown (`404 not_found`), by a list that names it no more, and by the answer `ended` to `ending`.
  - `ending` asks for the end of a VM the target can serve no more; the hub decides it under the lock a stop and a resume of the source take, so whichever comes first holds and the other one finds it.
  - Every order of a kept disk and every answer `stopped` names `kept_until`; the target stores it with the VM (`runner.workvm.kept_until`) before it acts on the answer, and only a later one replaces it.
  - While the hub may count the VM as running no time holds: the row has none from before `started` is sent until the hub names the next one, so no failed resume renews or shortens a time.
    An order `placed` or `accepted` may be older than a `started` whose answer was lost, so it brings no time back: only the hub's `stopped` does, for that attempt (`runner.workvm.started_attempt`) or a later one.
  - Without the hub's word the disk stays: a device that never reaches the hub again keeps a disk for which it heard no time.
  - After a restart no stored time counts before the new runner stored the hub's `stopped` of that placement with its time, because a runner of before the column may have run meanwhile, resumed the disk and left the old time in the row.
    A restart that finds a VM that ran, and a list that says `running`, clear the time; when that write fails, the old time stays in the row and still does not count.
    While the hub stays unreachable after a restart, every kept disk stays, also one whose time is over.
  - A VM in a slot the device lost without retiring it (§6.1) is out of reach, not gone: the restart and the guard of the boundary leave its row and its disk, the hub is asked as for every other one, and a resume is `refused`.
    The hub's word ends it, and `kept_until` as well while its row is `stopped`: its row is `deleting` then, and the disk goes with the next runner that has the slot, or with the slot once `workvm install` retires it.
    A VM that ran at the restart is left `stopping`, because its end is not confirmed; no time ends that row, only the hub's word does.
  - A disk that is physically gone (Lima no longer has the instance, or its slot was retired) is reported `ended`.
- What the hub holds, what the target does with the disk, and who decides:
  - `placed`, `accepted` without `kept_until`: no VM ran for the session; the target's failure ends it (`refused`), and what a former daemon left goes once the hub answered `ending` with this state.
  - `running`: the disk stays also when the VM is idle or the runner restarted; the hub ends it by `ending`, a lost lease, the source's release, or the end of its session or task.
  - `stopped`: the disk stays until `kept_until`; the hub ends it with that time or before, the target alone only from that time on.
  - `placed`, `accepted` with `kept_until`: a resume, the disk as for `stopped`; the target never ends it for its age while it works on the order.
  - `ended`, `cancelled`, `lost`, `refused`, or not listed: the disk goes.
- One guard holds the rule for every deletion of a row with a placement (`WorkVms._disk_goes`), asked before the row is marked `deleting` and again before its instance is deleted.
  It is closed unless the row itself holds a proof: `disk_proof` (`ended`, `unstarted` or `gone`), or a `kept_until` that is over; the one proof outside the row is that its slot was retired.
  `unstarted` and `gone` are proofs of one VM and stored by its ID, never for another VM of the same placement; `ended` holds for every VM of the placement.
  What could not be read or stored leaves no proof, so the disk stays, the log says `disk_held`, and the next list asks again.
- The places that may ask for the deletion:
  - the idle pass, for its age, and a start that needs disk room (`WorkVms._drop_one_stopped`), both again when the VM is marked `deleting`; a disk kept so is no room a start takes back in the device's disk figures either;
  - the end of a placement and the pass over VMs without an owner (`PlacedTarget._close`, `_clear`), after the hub's word;
  - the reconciliation after a restart, which only stops the VM, and the first start that finds a VM of a former daemon (`_left`, `_anew`), after the answer to `ending`;
  - the end of the task on this device, which leaves the VM to its placement (`WorkVms.close_task`); the session has no row here.
- Before the last report of a placement and in every pass the device deletes each VM of scope `placed` that no placement it carries owns; a deletion that fails is tried again at the next pass and holds no report back.
- After a restart of the runner a running placement is not taken up again: which calls already ran is known in memory only, so no command runs twice.
  The new runner first stops the VM with its disk and asks the hub for the end of the placement (`ending`, reason `restart`), because the source may have stopped or resumed it meanwhile.
  When the hub answers `ended`, the VM is deleted and `ended` reported with the reason `restart`; when it answers `stopped`, or not at all, the disk stays.
  A VM the device had stopped itself before the restart, as an idle one, keeps its disk: the device reports `stopped`, the hub holds the placement as `stopped`, and the session's next call resumes it.
  What is left of a placement that was never `started` is deleted once the hub says so, and the placement begins anew.
  What the session hears of a call that was open then: section 8, the work VM the hub placed on another device.
- **A stop keeps the disk, as for a VM on the session's own device (§7)**: the session's device tells the hub `stop` (section 8), and the hub holds the placement as `stopped` with `kept_until` (`agent_hub.workplace.store`, 03-api.md, `POST /v1/device/work-placements/cancel` with `action`).
  - The target that finds `stopped` in its list or in the answer to a report ends the calls and the stream, stops the VM and renews its lease no more.
  - The disk stays on the target, sealed with the task's key as before, for the target's `decisions.idle.workvm_keep_stopped_s` (24 hours by default) since the stop; a resume that fails does not renew that time.
    The target counts no time of its own: it goes by the hub's `kept_until` of the answer or the order, also after a resume that failed there and while the hub is not reachable, but after a restart only once a list came.
  - A stopped placement takes disk on its target, no RAM and no CPU, and no lease ends it: a target that goes offline keeps it.
  - A resume starts that disk on that device, after the device's physical check, or it says why not: the target is offline (`device_offline`), its runner may get no work VM (`device_outdated`), it refused, it fell silent, or the VM did not run within 5 minutes (`start_timeout`).
    The placement stays `stopped` then, and the session's call fails as one of a stopped VM whose disk is out of reach (`workvm_unavailable`); a new empty disk never takes its place.
    The target finds the resume as `placed` with `kept_until`; it reports a start that fails as `refused` and keeps the disk, and a disk that is gone as `ended` with the reason `disk_gone`.
  - Every resume is an attempt of its own, named by `resumed_at`, which the order names and every report repeats: a report or a request of an older one changes nothing.
    To a report of an older attempt the hub answers `stopped`, also when the session needs the VM again already: the VM stops, so no call from before goes on, and the newer attempt starts from the disk.
    A VM that still runs when an attempt begins, because its stop failed, stops first; while its end is not confirmed the attempt is `refused` with `workvm_unavailable`.
    After a restart of the runner an attempt waits until the VM of its own placement was taken up, not for any other VM.
  - A resume never moves to another device, although a start may take any ([E-92](../KONZEPT.md#e-92)): the disk is on this one.
  - The hub ends the placement, and the target deletes the disk, once the time passed, the session ended, the task closed, the source no longer names the placement, or `work_vm_anywhere` went off.
    A target that was offline then deletes it when its desired state no longer lists the placement, and one that knows `kept_until` from that time on, also while the hub is not reachable, unless its runner restarted since the last list.
  - A stopped disk outlives a restart of the runner like a stopped VM of the device's own sessions: nothing runs in it, and the calls after a resume have a key of their own, so none from before is repeated.
    Its row names the placement (`runner.workvm.placement`, set before `accepted`), and the new runner deletes every disk no listed placement keeps, also when the list is empty.
  - A resume is handed over once the hub answered `started` with `running`; until then the row of the VM is `running` with `stopped_at` still set.
    A runner that ends in between served no call in it, so the new one stops that VM and keeps its disk, and the placement starts it again.
  - Of the hub's answers to a resume only `not_found` or a named end ends the placement on the target.
    When the hub refuses `accepted` or `started` of a resume otherwise (401 or 403, for example), or the resume fails unexpectedly before it was handed over, the VM stops, its disk stays, and the next list decides.
    When the hub counted that resume all the same, its list says `running`; the target then reports `stopped`, and the disk stays.
  - A placement the hub lists `running` whose VM is to stop with its disk (an idle stop a restart cut off, a resume only the hub counted) may have a VM Lima cannot end now.
    The target then reports neither `stopped` nor `ended`: it keeps the disk and the lease (`alive`), serves no call, and asks for the end again with every list.
    That is over once the end is confirmed (`stopped`), once the hub lists the placement no more, or once the device's own keep time since the stop has passed: then the target asks for the end (`ending`), and with the hub's `ended` the disk goes, with the reason `restart`.

### 12.2e Model access of a run (ADR-2970)
- `model`: `{models, max_tokens}`, 1 to 4 model IDs the access of the session covers and 1 to 20,000,000 tokens.
  The command finds the address of the central model relay in `ANTHROPIC_BASE_URL` and the token of the run's own grant in `ANTHROPIC_AUTH_TOKEN`.
- Only for a run the hub places (§12.2a), and only on platform devices; without the hub's placement the run is refused `params_invalid` before any VM.
  An ask the hub refuses - a model the session's access does not cover, no access, a device of an organization, another provider - fails `params_invalid` with the hub's sentence.
- After the workspace arrived the target asks the VM for its key (`workvm-job relaykey`), names it to the hub with its report `alive` every 3 seconds and gets the sealed grant in the answer, for at most 90 seconds; a report still being retried then is cut off, and a later grant is not used.
  Then it reports `started` and starts the job with the ciphertext, which only the helper in the VM opens.
- Without a grant the run ends `error` with the reason `start_failed`, its command never starts, and `tail` says what was missing:
  no executor that serves the relay is online, no grant came in time, or the work image is too old (helper version below 10).
- A target that restarted after it named a key gives the attempt back before `started` (`refused`, reason `run_key_taken`), because its new VM cannot open a grant for the old key; the hub places the run again.
- The relay refuses a model the run did not name, every request after the limit was reached, a fifth one at once and every request after the run ended or the hub stopped listing it (05-runner.md §10.2a).
  A request whose usage stays unknown uses up the rest of the limit.
- The token is masked in the output like a vault value.
  The root of the VM, so also the command, can read it until the run ends and use it from elsewhere; the limits bound that and do not prevent it.
- What the run used is booked to its session (03-api.md, outbox item `run_usage`).
- First use: the relay has to be switched on by an operator, which affects every session ([central-executor.md §13.8](../runbooks/central-executor.md)), and `placed_test_runs` has to be on.

### 12.2f Nothing of an ended run stays on a device (rule E-112, ADR-5898 step 2)
- Every path of a run removes what the run put on its device (§12.2 to §12.2c).
  Below them lies one net, `agent_runner.workvm.runremains`: each round of the daemon task `workvm` (60 s) lists what lies on the device for a test run, leaves out what something still holds, removes the rest and looks once more.
  So a remainder goes without a restart and without a person, whether its run ended normally, failed, was cancelled, ran out of time, lost its runner or its device, or ended without the runner noticing.
- What is looked at, and what holds it:
  - the VM of scope `run` with its instance, disk and slot: the run or the attempt that got it, a run a restart left that waits for its operation, or a start in flight; a row `deleting` is tried again by the sweep and counts meanwhile;
  - the scratch directory `<runner home>/tmp/test-run-*`: the run that made it;
  - the kept files of an operation in `<runner home>/run-files`: the operation while it is `accepted` or `executing`;
  - the record and the sealed parts of a placed attempt: its task, a run a restart left, or its sealed result;
  - the sealed result of a placed attempt (`runner.placed_result`): the device of its session, until the time the hub named;
  - the archive of result files (§12.2c): its row, until `kept_until`.
- A run that has no end although its operation is over gets one first (`error`, `vm_lost`, with its final event), and then the rows of `runner.test_run` of every operation that is over are deleted.
- Two things stay for a documented function, and do not count before their time: an archive of result files until `kept_until`, because a later run of the task or `workvm_sync` may ask for it on this device (ADR-2488), and a sealed result of a placed attempt until the hub's time for it, because it is still on its way.
  After that time they count like everything else.
- Not counted at all: the rows of `runner.workvm` in state `deleted`, which are bookkeeping (identity, size and times) and hold no output and no file, and the records of CI checks, which are no test runs.
- The reading is the number and the bytes of what is still there after the removal: 0 and 0 in the normal state.
  The bytes are those allocated on the disk, as far as they can be read; a part that cannot be measured counts with 0 bytes.
  It is not known, and never 0, before the runs of the runner before this one were judged, while the volume of the slot homes is away (§6.1, HOT-25) and after a look that failed.
- The look runs in the daemon task alone; a request and a metrics sample only read its last result.
- Way of the reading: the optional fields `run_remains` and `run_remains_bytes` of the device's metric sample, sent only to a hub whose device state says `report_run_remains`, so an older hub refuses no sample and an older runner is simply not known; then the device list of the Agent API and the alert `agent-runner-run-remains` ([08-monitoring.md](08-monitoring.md)).
  The textfile gauges are `agent_runner_device_run_remains` and `agent_runner_device_run_remains_bytes`, absent while the reading is not known.
- Log lines: `runner.testrun remain_found kind= ... bytes=` for what the look found and removes, `runner.alert run_remains kind= ... bytes=` for what is still there, and `runner.workvm step_failed step=remains_pass` with the cause.
  `kind` is `vm`, `scratch`, `result` or `file`.
- [runner-host-inventory.md](../runner-host-inventory.md#what-a-test-run-puts-on-a-device) lists each thing with the path that removes it.

### 12.3 Logs
- The hub stores no full log (ADR-080, addendum of 2026-12-12): the complete output of a run, a work VM job, a job on a Mac or a CI check often holds file contents, a copy of code in the sense of the owner's decision.
  No output is sealed or uploaded; a log an older runner sealed into its cache is never sent (`upload_skipped code=log_not_kept`).
- A result names its log as `{bytes, kept}`: `bytes` the full length of the output, `kept` where the complete output stays - `machine` (a work VM job or a job on a Mac: in that VM or on that Mac while it lives, read with `workvm_output` and an offset) or `nowhere` (a `test.run` and a CI check: their VM goes with them; the result keeps the `tail` and the counts).
  `null` without output.
- A log the hub stored before 2026-12-12 (`{object_id, bytes, stored_bytes, truncated}`, an object of kind `log`, 04-crypto.md §4.12) stays (E-66): members with `task:read` read it with `GET /v1/tasks/{task}/logs/{object}` and `.../chunks/{index}` and open it in the browser or `agent-platform test log`.
  The hub sees sizes, never content.

### 12.4 Event `test.run`
Scope `wg`, author the device, right `device_assigned_wg_session`, header `session` and `task` set: `{run_id,
operation_id, kind, command, cwd, size, state, exit_code, started_at, ended_at, duration_ms, ready_ms,
summary, log, reason}`, written when the run starts (`running`) and when it ends: `command` is its program name (its first
word, at most 64 characters, `""` when that is no plain word), beside it `command_bytes`, `command_sha256` and
`command_lines` of the whole command, and there is no `tail` - the hub stores no file contents
(owner decision of 2026-12-12, 03-api.md §10 "Stored forms"); the session gets the tail with the operation's answer, and
the operation's `operation.result` event holds the result without it.
Events written before carry `tail` and the
whole command.

### 12.5 Tests
`tests/platform/runner/workvm/test_testrun.py` and `test_lifecycle.py` (fake Lima, fake helper, real PostgreSQL),
`tests/platform/runner/contexts/test_logs.py`, the hub's log routes and pruning, the crypto vectors, the web log
reader and viewer, and the hermetic E2E scenario of test runs (red run → change → green run → pull request; a log over
1 MiB; VMs gone after failure and time limit; restart; duplicate; credit; closing the task).

## 13. Browser sessions (KOR-44, ADR-085)
Concept idea 28, idea 44, interpretation A6: the browser is requested through the platform; a temporary Ubuntu VM with
Chromium, driven through controlled tools, every action recorded, the picture live for watchers, the VM removed after
use.
The work VM and its free browser (`workvm_browse`) stay as they are and unwatched (E-09).

### 13.1 Operations
| Type | Params | Result | Dedupe |
|---|---|---|---|
| `browser.open` | `{url?: http(s) ≤ 4096, idle_seconds?: 60–3600}` | `{browser_id, created, state: "open", workvm_id, ready_ms, idle_seconds, url, title}` | none (idempotent: the open browser session of the session is returned with `created:false`; a `url` is opened in it) |
| `browser.close` | `{}` | `{closed, browser_id (null when none), actions, reason}` | none (idempotent: nothing open is `closed:false`) |

- `browser_id` = `br-<12 hex>`.
  One open browser session per session; a subagent gets its own (its session).
- **Implicit open** (E-05): a browser tool of a session without an open browser session opens one first with the
  same checks (`browser.state` `starting` then `open` with `implicit: true` and `operation_id` null, like the implicit
  work VM of §7); its answer carries the notice "A browser was opened for this call (browser.open)."
  A failure is the
  tool error `unavailable` with the reason.
- `idle_seconds` default `decisions.idle.browser_s` (600).
  `ready_ms`: request to a browser that answers.
- The operation fails only when no browser came up: `credit_exhausted`, `workvm_unavailable`, `timeout` (capacity queue;
  no fixed number of browser VMs, the device admission decides, ADR-075 addendum 2),
  `upstream_error` (VM or browser did not start; retryable).
  A `url` that does not load still opens the browser.
- `reason` of `browser.close`: `browser_closed`, or the reason it had already ended with (then `closed:false`).

### 13.2 The browser VM
- A `runner.workvm` row of scope `browser` (runner migration 0028; `session_id` = the requesting session): pool,
  queue, slot, RAM, disk, boundary (§6 including §6.6), monitoring and billing as a run VM (§12.2); its cores are `BROWSER_CPUS` held to the hub's cap (`WorkVms.cores_for`), so 1 core and 2 GiB while the hub caps the scope `browser` (§12.0a), named at its request.
- `runner.browser_session (browser_id PK, operation_id, session_id, task_id, org_id, wg_id, workvm_id, state open|
  closed, seq, idle_seconds, url, ready_ms, opened_at, last_call_at, closed_at, close_reason)`; at most one `open` row
  per session (unique partial index).
- Teardown reasons (new): `browser_closed` (`browser.close`), `browser_idle` (no browser call for `idle_seconds`),
  `vm_lost` (the VM stopped answering; a new one follows on the next call); and the existing `session_ended`,
  `task_closed`, `credit_exhausted`, `restart`, `failed`.
  The session's end, the task's close, the credit stop, close
  and idle **close the browser session** with that reason.
  The VM is deleted in a `finally` shielded from
  cancellation; a failed deletion stays `deleting` for the sweep.
- **Failure and restart** (idea 44): a call that runs into its time limit answers `ok:false` with `error` "timeout"
  and keeps the VM (a slow page is not a failure).
  Only when the helper then does not answer a probe (`selftest`, 10 s)
  or the VM is gone, the VM is deleted (`vm_lost`).
  A runner restart deletes the browser VMs (with the run and login
  VMs: their owner went with the old process; `restart`, §7 - task and session work VMs are adopted, ADR-059
  addendum 5) but keeps the browser sessions open.
  The next call of an open browser session without a live VM obtains a fresh VM, writes
  `browser.state` `restarted` (reason `vm_lost` or `restart`) and answers with the `notice` "The browser VM failed and
  was started again; open pages, cookies and sign-ins are gone." – `browser_navigate {url}` runs on the fresh VM, any
  other tool answers `ok:false` with that notice and the blank page.
  `seq` continues; idle still closes such a
  session after `idle_seconds`.
- **A person on the screen** (ADR-106 section 4a): from the offer of the screen until the connection ended, the idle pass leaves the browser open and its idle time starts again at the end.
  Every action of the session meanwhile answers `ok:false` with a sentence that a person has the screen (the record keeps the attempt), and `browser.close` and a `browser.open` with a `url` are `failed upstream_error` with that sentence.
  A refused action never goes to the browser VM, so it counts neither as in flight nor as an effect of the task (ADR-631 section 6).
  An action that already runs ends first.
  The end of the session, of its task and of the credit still close the browser session.
- Log lines `runner.browser opened browser_id= ready_ms= workvm_id=`, `runner.browser restarted browser_id=`,
  `runner.browser closed browser_id= reason= actions=`, `runner.browser live browser_id= frames= bytes=`.

### 13.3 Helper in the VM (`/usr/local/bin/workvm-browser`, work image)
Node with the image's Playwright; the runner runs it over Lima's SSH as `sudo /usr/local/bin/workvm-browser …`:
- `serve` – the daemon (transient unit `workvm-browser`, started by `call` when absent): one persistent Chromium
  context (with a window on the virtual display `:99` of Xvfb when installed - a person can take it over by VNC,
  ADR-106 -, else headless; viewport 1280×800, profile `/var/lib/workvm-browser/profile`, downloads
  `/var/lib/workvm-browser/downloads`), dialogs accepted and reported, listening on `/run/workvm-browser.sock` (root,
  0600).
- `call` – reads one JSON request `{tool, arguments}` on stdin (`browser_navigate` never carries `query`: the runner
  turns it into `url`; `path` arguments are not passed; `browser_upload` carries `files`, the VM paths the runner
  copied the workspace files to, instead of `paths`), prints one JSON line, at most 25 s: `{ok, error, notice, url,
  title, tab, tabs: [{index, url, title, active}], snapshot, masked, result, file}` – text, no picture of the page
  (ADR-085 amendment of 2026-12-12).
  Only a request with `"picture": true` gets `image` `{width, height, jpeg}`
  (the viewport JPEG, at most 960 px wide and 100 KiB) as well: the login sandbox's check for humans (ADR-100), whose
  picture the hub only relays; the platform browser never asks for one, and its runner drops an `image` unread (also
  the one a helper of an older work image adds to every answer); `masked` true when the
  typed target was a password field; `result` the JSON text of `browser_evaluate` (≤ 24000 characters) or null;
  `file` `{path, name, bytes}` (a regular file below
  `/var/lib/workvm-browser/` the runner brings into the workspace: the download, or the PNG of `browser_screenshot`)
  or null.
  Snapshots cover the main frame and its frames (refs unique across frames); a popup becomes a new tab.
- `stream FPS QUALITY WIDTH` – prints the screencast of the active tab (Chromium `Page.startScreencast`, a frame only
  when the page changed; one picture at once when the stream starts or the tab changes, and again after 10 s without
  a frame, so a page at rest shows too): per frame one header line `{"bytes":N,"width":W,"height":H}` and N JPEG bytes; ends with
  stdin.
- `selftest` – starts the daemon, opens `about:blank`, prints `{"ok":true}`.
  The runner caps every answer (header line ≤ 4 KiB, call answer ≤ 4 MiB, frame ≤ 512 KiB), validates it against a
  closed schema and treats anything else as a failed helper (`vm_lost`).

`/usr/local/bin/workvm-vnc` (Python, ADR-106 §2; packages `xvfb`, `x11vnc`): `start` reads a one-time password
(8 letters or digits) on stdin and serves the display `:99` with `x11vnc` on the VM's loopback port 5900 for exactly
that password (`{"ok":true}`; transient unit `workvm-vnc`, a running server is replaced; the clipboard goes only from the viewer to the screen, ADR-106 §4c); `connect` joins stdin and
stdout with that port (one long-lived process per viewer, the runner carries the bytes through the hub's tunnel);
`stop` ends the server and removes the password file below `/run/workvm-vnc` (0700); `selftest` checks the packages.

### 13.4 Tools (03-api.md §8.1)
Forwarded like the work VM tools (§3: journal `workvm.call`, no read audit, visible as `session.tool`).
Without an
open browser session the first call opens one (§13.1).
`target` is a `ref` of the last snapshot (`e12`, `f1e3` in a
frame) or a Playwright selector (1–1024 characters).
`browser_type` fills the field at once (no per-key timing).

- Tool: `browser_navigate`
  - Input: `{url?, history?: "back"|"forward"|"reload", query?: 1–512, wait_until?: "load"|"domcontentloaded"|"networkidle"}` – exactly one of `url`, `history`, `query`
- Tool: `browser_snapshot`
  - Input: `{}`
- Tool: `browser_click`
  - Input: `{target?, x?, y?, double?: bool, button?: "left"|"right"|"middle"}` – `target`, or the viewport point `x` 0–1279, `y` 0–799
- Tool: `browser_hover`
  - Input: `{target}`
- Tool: `browser_type`
  - Input: `{target, text: 0–65536, submit?: bool, clear?: bool (default true)}`
- Tool: `browser_select`
  - Input: `{target, values: 1–64 strings ≤ 1024}`
- Tool: `browser_press`
  - Input: `{key: 1–64}` (`Enter`, `Control+A`, …)
- Tool: `browser_scroll`
  - Input: `{target?, dy?: −100000…100000 (default 600)}` (with `target`: into view)
- Tool: `browser_wait`
  - Input: `{text?: 1–1024, gone?: 1–1024, url?: 1–4096 (substring of the URL), ms?: 0–20000, timeout_ms?: 0–20000 (default 10000)}` – at least one of `text`, `gone`, `url`, `ms`
- Tool: `browser_evaluate`
  - Input: `{expression: 1–65536}` – JavaScript run in the page (`page.evaluate`), its JSON result in `result`
- Tool: `browser_upload`
  - Input: `{target, paths: 1–16 workspace paths}` – the files of the workspace into a file input
- Tool: `browser_dialog`
  - Input: `{action: "accept"|"dismiss", text?: ≤ 4096}` – how the next dialogs are answered (default accept; `text` for `prompt`) until changed
- Tool: `browser_tabs`
  - Input: `{action: "list"|"new"|"select"|"close", index?: 0–63, url?}`
- Tool: `browser_download`
  - Input: `{target?, url?, path?: workspace path}` – exactly one of `target`, `url`; default path `.browser/downloads/<file name>`
- Tool: `browser_screenshot`
  - Input: `{path?: workspace path, full_page?: bool}` – PNG, default `.browser/screenshots/<browser_id>-<seq>.png`

Every tool but `browser_snapshot` also takes `snapshot?: bool` (default true; false leaves `snapshot` empty to save
tokens).
Answer of every tool: `{browser_id, seq, ok, error, notice, url, title, tab, tabs: [{index, url, title,
active}], snapshot, result, file}` – `error` and `notice` text or null; `snapshot` the accessibility snapshot of the page after the
action (lines `- <role> "<name>" [ref=eN]` with `value=`, `checked`, `href=` and headings and visible text, at most
24000 characters, `[…truncated]` at the end when cut); `file` `{path, name, bytes}` or null (download, screenshot).
A failed action is `ok:false` with `error` (not a tool error).
`browser_navigate {query}` needs the hub's
`decisions.browser.search_url` (a URL template with `{q}`; empty = off, the default; ADR-820): while it is off the
answer is `ok:false` with "Automated
search is not switched on: open a search page with url, like a person."

### 13.4a A person's tool operates the browser (`browser.operate`, ADR-5285)
- Root `{session}`, `workvm/requests.py`; the rules of a step are `workvm/browser_rules.py`, which the tool checks with too.
  The session must run on the device and its task belong to the user, else `failed no_session`; a session placed there a moment ago is awaited up to 60 s.
- The device answers `{step: "operate", key}`, joins `GET /v1/device/vnc/{request}` and reads messages (`vnc/messages.py`): four bytes of length, one JSON object of at most 4 MiB, then the bytes it announces.
- A step is `{tool, arguments, files?: [{name, bytes}]}`.
  `tool` is a tool of §13.4 or one of:
  - `open` `{url?, idle_seconds?: 60–3600}`: like `browser.open`, recorded `implicit: true`; the answer also has the answer of the page that is open then (of the navigation to `url`, else of a snapshot) and `session_vm`, the device's state of the VM the session itself runs in;
  - `close` `{}`: like `browser.close`;
  - `key` `{}`: the public key of the browser's helper; `unavailable` when the browser was started again for it, since its page is gone.
- The answer is `{ok: true, result, file?: {name, bytes}}` or `{ok: false, error: {code, message}}`.
  `result` is the answer of §13.4 with `idle_seconds`, `closes_at` and `human_check` (`widget`, `page` or null).
- `browser_type` takes `secret` instead of `text`: `{url, value}` sealed to the helper's key with HPKE (04-crypto.md §4.13a).
  The helper reads the origin of `url` itself, types the value only into a field of that origin (a label stands for its field); the record's text is `"••••"`.
  The field itself is covered from then on: in every snapshot it is a field with the value `"••••"`, whatever it holds or its type is, in every picture dots, and no name is read from it.
  A field that takes only a part of the value is emptied, also of what stood in it before, and the action fails.
  It is a part when a character of the value is missing, whatever the field adds and however long it gets.
  Another writing of the whole value stays and is masked as well; a text shorter than the value only when nothing but spaces or line breaks is missing.
  These are all there are:
  - another order or case, Latin and Greek letters without their accents or strokes, other kinds of quotes and dashes, the plain form of a character such as a ligature or a full-width digit;
  - dots in place of characters, one for each as it was typed, also for a space or a separator unless the field shows as many between its characters;
  - dropped spaces or line breaks;
  - a separator (`.,:;/()+_'-`) between other characters replaced by another one or a space, when the field has one between its characters for each that stands for no other, or a dot;
  - a phone number in its international form (`+` or `00`, also in brackets) that ends with all its digits in order, its first zeros (in Hungary `06`) aside, one with a zero more behind its country code, or one without its brackets and a `(0)` directly after the country code; another first digit that the field drops, such as the 8 of a Russian number, is missing;
    the country code stands for no area code after a zero, also where the two look alike (`041` and `+41`);
    one zero more in front fills a number up, unless a space, a bracket or a `(0)` then sets a country code apart (`0041 123` for `041 123`);
    a zero behind a country code of two or three digits that a `+` or a gap sets apart makes up for no area code that looks like it (`+41 0123` for `041 123`);
  - an e-mail address with its domain in ASCII.
  Everywhere else the helper masks the value, and it refuses a screenshot that would show it.
  One browser takes either `browser_evaluate` or vault values, whichever comes first, and refuses the other one until it is closed and opened again.
  A helper that starts again in the same VM after a vault value was typed begins with an empty profile.
- The files of `browser_upload` follow the step, at most 100 MiB together; a download or a screenshot follows its answer.
  Nothing of them reaches the session's workspace.
  A download is `file` in the VM and on the command lines; its own name is only in the answer.
  The idle time does not end the browser while the files of a step arrive, nor before the step that follows them has run.
- An action without an open browser is `not_found`; it opens none.
- The conversation ends `closed` (the tool left), `idle` (120 s without a step or a byte of its files), `timeout`, `unpaired`, `broken` or `unreachable`.
  Nothing of a step is logged; the log lines `runner.operate offered|closed|failed` name the session, the request and the reason.

### 13.5 Events
- `browser.action` (scope `wg`, author the device, right `device_assigned_wg_session`, header `session` and `task`
  set), one per tool call: `{browser_id, seq, tool, action (≤ 64), target (≤ 1024, or null), text (≤ 1024, or null;
  `"••••"` for a password field), url (≤ 8192), title (≤ 1024), tab, ok, error (≤ 2048 or null), notice (≤ 1024 or
  null), at, duration_ms}` – text only, no other field: the entry carries no picture of the page (the hub stores no
  pictures, [ADR-085](../adr/085-browser-as-platform-operation.md) amendment of 2026-12-12).
  The text of a `browser_type` that did not succeed is `"••••"` as well, because nobody can say then whether the field was a password field.
  The body is sealed under
  the workgroup key: the hub cannot read it, so the runner, which writes it, holds the rule.
  **Readers** (the web
  client, `agent-platform browser show`) drop the legacy fields `image` and `image_omitted` of an entry stored before
  that day unread, whatever they hold, and show it like any other entry (not invalid); any other extra field makes the
  body invalid.
  A **watched kind** (§13.6).
  Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
  P7): the browser VM's guest builds the record and hands it sealed, and the party open decision D-538-3 names for the
  session's events writes the event; until then its author is the device.
- `browser.state` (same scope, author, right): `{browser_id, operation_id (null when implicit), implicit, state:
  "starting"|"open"|"restarted"|"closed", workvm_id, reason, url, actions, ready_ms, idle_seconds, opened_at,
  closed_at}`; `starting` before the VM
  is obtained (countdown), `open` when the browser answers, `restarted` after a failure, `closed` with its reason.

### 13.6 Watched kinds and the live picture
- **Watched kinds** (one list at the hub, `agent_hub.events.watched`): `session.terminal` (frame `terminal`, stream
  parameter `terminal`) and `browser.action` (frame `browser_action`, parameter `browser`).
  A watched kind is stored
  like any event but returned by `GET /v1/scopes/{scope}/events` only when `kinds` lists it, never by device pulls
  or device hints, and sent live only to streams that watch the event's session with that parameter.
  Terminal output
  is replayed after the stream's cursors as before; `browser.action` is **not** replayed on the stream (a long record
  would fill the stream buffer): a viewer reads the record with the events route and gets new entries live.
  The bus
  message of a new event names its kind and session, so a hub process reads a watched-kind event only when one of its
  streams watches that session.
- **Watching**: `GET /v1/stream?browser=<session_id>` (repeatable, at most 3, `task:read` of the session, audit
  `read.stream.browser` once per stream) with `browser_kbps` 100–10000 (default 1000).
  Per hub process and watched
  session the lease `hub.browser_watch (session_id, instance, until, kbps)` is written when the first local stream
  starts watching, renewed every 10 s (`until` = now + 30 s, `kbps` the largest wish of the local streams) and
  **deleted when the last local stream stops watching** (a process that dies leaves a lease that ends with its
  `until`).
  The first lease of a session sends the session's device the hint `browser {session_id}`, and every renewal
  sends it again (a runner that already streams ignores it).
  A stream that starts watching gets the stored latest
  frame at once (frame `browser_live`).
- **Per stream**: `browser_live` frames do not queue.
  Each stream has one slot per watched session: a newer frame
  replaces one not sent yet, frames do not count towards the stream buffer's overflow, and a stream sends a frame
  only within its own `browser_kbps` (byte budget; a held frame goes out when the budget allows).
- **Frames**: `POST /v1/device/sessions/{session}/browser/live` (device signed; the session runs on the calling device
  in a workgroup it is assigned to, else `403 forbidden`) `{frame?}` → `{until, kbps}` (the latest lease and the
  largest `kbps` among valid leases) or `409 not_watched` (no valid lease; the runner stops streaming).
  A frame (≤ 512
  KiB ciphertext, 04-crypto.md §4.13; `epoch` an epoch of the workgroup, else `400`) replaces `hub.browser_live` of
  the session (one row, unlogged) and is published
  as `browser_live {session_id, frame}` (to the readers of the session's workgroup) through the bus as a reference (`{session_id, seq}`); every hub process
  reads the row and sends the frame to its streams watching that session.
  The hub keeps no other frame: the row is
  the relay of the live picture, not a record - it holds only the newest frame, is deleted with the last valid lease
  of the session (at once when the last watching stream of the last process ends; a lease a dead process left ends
  with its `until` and the next renewal pass of any process removes the frame, so at most about 40 s), and as an
  unlogged table it is in no write-ahead log and no backup and is emptied by a crash recovery.
- **Runner**: on the hint it starts `workvm-browser stream` for the session's open browser session (none open: it
  ignores the hint), seals each frame, posts it when the byte budget allows (`kbps`, capped by
  `decisions.browser.live_max_kbps`, at most 5 frames per second, JPEG quality 60, at most 1280 px wide), keeps the newest frame
  that did not fit the budget and posts it as soon as the budget allows (a page that stops changing still shows its
  last state), and posts an empty body when it posted nothing for 10 s. `409 not_watched`, a closed browser session
  or a lost VM end the stream: at most 10 s after the last viewer left.
  No viewer: no stream, no frame, no bandwidth.
  The frame `seq` is a counter of its own per browser session (not the action `seq`).
- **Viewer**: shows only frames of the `browser_id` of the session's newest open `browser.state`, only with a `seq`
  above the last shown, and labels a frame older than 30 s with its age.

### 13.6a Limits of the platform browser
- The browser VM is a work VM with the outside boundary: it reaches the internet, not the session's own work VM.
  To
  look at an app running in the work VM, the session uses `workvm_browse` or a Playwright script there (not recorded,
  not live, E-09).
- Watch only: a captcha or a second factor stops the session at that page: it finishes everything else and reports the page as not done (ADR-2911).
- The record keeps every action as text like every event of the task (no own quota; an entry is a few hundred bytes
  up to a few KiB).
  It keeps no picture: the hub stores no pictures (ADR-085 amendment of 2026-12-12).
  A screenshot the
  session asks for (`browser_screenshot`) goes into its workspace only.

### 13.7 Web search (KOR-29 stage c)
Claude Code's own `WebSearch` (run by the model provider) is allowed for sessions whose model access is `api_key` or
`subscription` and stays denied for `platform`.
A paid search interface and the automated query of a search engine
wait for the client's decision (F9); until then the switch `decisions.browser.search_url` is empty (§13.4).

### 13.8 Tests
`tests/platform/runner/workvm/test_browser*.py` (fake Lima, fake helper, real PostgreSQL), the helper's own test
(`tests/platform/images/test_workvm_browser.py` with a local page in Node), the hub's watched kinds, watch leases and
live route, the crypto vectors `contracts/vectors/browserframe.json`, the web record view (windowed, volume test) and
live view, `agent-platform browser`, and the hermetic E2E scenario E2E-66 (open a page of a local test server, sign in
through its form, download a file; the record as text, no picture in it or at the hub; the live picture on desktop and phone; VM gone after
`close` and after idle; a killed VM restarted on the next action with the record complete; zero-knowledge scan; a
foreign task's browser not watchable; the browser VM reaches neither the device nor the internal network).
