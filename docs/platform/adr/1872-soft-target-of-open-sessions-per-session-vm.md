# ADR-1872: A soft target of 12 open sessions orders the running 4-core session VMs; measurements stay decisive

Status: Accepted (2026-12-19, the owner's order to place sessions on the 4-core, 8 GiB session VMs adaptively toward 12 open sessions, without a slot limit).
It keeps every gate of [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md) addendum 1, [ADR-539](539-runner-vms-never-run-out-of-disk.md) and [ADR-075](075-resource-choice.md) addendum 2: no fixed number of sessions per VM.

- [KONZEPT](../KONZEPT.md): [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-84](../KONZEPT.md#e-84), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The hub names a soft target of open sessions per running session VM of a package in the device state - 12 for 4 cores and 8 GiB.
  The runner orders its running VMs of that package by it (below the target the fullest first, then the least full) and holds back a VM whose measurements show it crowded, which takes a session only when no other running, stopped or new VM can be had.
  Every measured gate stays and decides first; the target never refuses a session, never starts a VM for the count alone and is never a limit.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A session VM of a workgroup is a 4-core, 8 GiB package (`session_vm_cpus` 4, `contracts/vm/packages.json`), and DFX keeps that size.
- Before this decision step 2 of the placement (`agent_runner.vm.lifecycle`, 05-runner.md §3.3) took the first running VM by VM ID that passed the room check (§3.3.1).
  That fills the VM with the smallest ID until its reserve gives out, however many sessions it already holds, while a second running VM of the workgroup stays nearly empty.
- Evidence of 21 days (2026-11-29 to 2026-12-19): 8474 session assignments on 146 VMs of this package.
  Stable 5-minute intervals with 10-12, 13-14, 15-16 and 17-22 open sessions had 4.00, 3.36, 3.05 and 2.60 GiB `MemAvailable` in the median.
  Fine samples of 2026-12-19: 16 open and 11 working at 1934 MiB available, 22 open and 8 working at 1899 MiB, both with low CPU.
  A sustained example of 20 open and 5-9 working kept 2597-2699 MiB available over single 5-minute windows.
  Older samples showed out-of-memory failures around 22 and 25 open.
  Memory per session: working 274 MiB in the median, heavy about 400-450 MiB, idle 219 MiB.
- Rule E-78 point 3: the hub decides how capacity is used; the device only carries out what the hub decided and measures.

## Decision

1. **The hub decides the target.**
   `GET /v1/device/state` names `session_vm_open_targets: [{cpus, memory_mib, open}]` for the packages of the device's class that have one (`agent_hub.placement.density.OPEN_TARGETS`, a constant: no statement, no setting).
   Today one entry: 4 cores, 8192 MiB, 12 open.
   The runner has no default and no setting of its own: without the field, and for every other package, the order by VM ID stays.
2. **Open sessions.**
   Every main session and every subagent that has neither ended nor been suspended counts on its own.
   On the guest's measurement (`Room.open`): the sessions it reports open (a starting one included), the sessions placed on the VM that it does not report yet, and the resumes held there - each once, so a loading session is not counted again as pending.
   For the order a single statement of the runner store counts the same per VM (`records.open_counts`), without any request to a guest.
3. **Order.**
   The running VMs of the package are measured in this order: below the target the fullest first (it fills one VM toward 12 before it opens another one), then at or above the target the least full first; ties by VM ID.
   The first VM that passes every gate and is not crowded takes the session.
   At most as many guests are measured as before: the loop still stops at the first VM taken.
4. **Crowded, by measurement only.**
   A VM that passes the room check is still held back when:
   - `dense`: it has the target or more open sessions and less than 64 MiB per open session from the target on stays above the reserve after one more largest task (13 open: 128 MiB, 16: 320 MiB, 20: 576 MiB);
   - `heavy`: 8 or more of its open sessions use 400 MiB or more and less than one more largest task stays above the reserve after one more largest task - whatever its CPU;
   - `load`: it has the target or more open sessions and its load per vCPU after one more task's share exceeds 70 %.
   A crowded VM is passed over as `crowded` (`agent_runner_vm_room_checks_total{result="crowded"}`).
   The order goes on as before - another running VM, a stopped VM, a new VM -, and while a crowded VM is there no idle VM of another workgroup is stopped for the new one's slot.
   Only when none can be had does the crowded VM with the most room above its reserve take the session, measured again and only while it still passes every gate (`density=crowded_fallback`).
5. **What stays.**
   The reserve of the larger of 2048 MiB and 25 % after one more largest task (main session and subagents together), the pending and held room of starts and resumes, memory pressure, swap, the load gate `VM_LOAD_MAX_PERCENT`, the free disk minimum, an unmeasured guest as no room, the preferences of step 1 (a resume's own VM, a pinned VM, a parent's VM), checkpoints, the golden and size rules, cordons, test workgroups' own VMs (`vm_dedicated`), the device admission and the hub's choice of the least-loaded device.
   The hub's device fit (`agent_hub.scheduler.core.Candidate.fit`) counts no open sessions against the target: the room of a running VM stays unbounded there, and the legacy `sessions_per_vm` of an older runner is not set to 12.
   No session is moved, stopped, resized or evicted.
6. **Diagnostics.**
   The line `runner.vm.placement` names `density=under|over|crowded_fallback open= target=` when the target chose, and `passed_over=<vm>:crowded` for a VM held back.

## What it means in numbers

For the 4-core package, with a largest task of 300-450 MiB and the median memory of the evidence:

- below 12 open a VM is filled before a second one is opened, as long as the room check passes;
- 13-16 open keep 650-1000 MiB above the reserve in the median and stay open for light work;
- 17-18 open stay open while their sessions are light (a largest task of about 250 MiB and 2.9 GiB available);
- 20 open with about 2.6 GiB available (the sustained example) are crowded: the next session goes to another VM, a stopped one or a new one, and back to that VM only as the last resort;
- the two low-memory samples of 2026-12-19 (16 open at 1934 MiB, 22 open at 1899 MiB) already fail the reserve and take nothing, before and after this decision;
- 8-10 heavy sessions keep room for one more of them to grow before a VM takes more.

## Observable difference to before

Two running 4-core VMs of a workgroup: `vm-a` with 14 open sessions and 3.3 GiB available, `vm-b` with 3 open and 6 GiB.
Before, the next session went to `vm-a` (smallest ID, room check passed) and kept going there until its reserve gave out at about 20-22 open.
Now it goes to `vm-b` (below the target), which is filled toward 12 before `vm-a` gets another one.
With a single VM at 20 open and 2.6 GiB available, before it took the session; now a stopped or new VM does, and the crowded VM takes it only when none can be had.

## Consequences

- Fewer dense VMs near the out-of-memory region, without more VMs for light load: a VM below the target is always preferred, and the target never starts a VM by itself.
- A runner older than this decision reads past the field and keeps the order by ID; a hub older than it sends no field.
- Rollback: remove the entry of `OPEN_TARGETS` (or revert the change); the runner falls back to the order by ID at the next device state.

## Rejected

- `sessions_per_vm` 12 or any count limit: it would refuse or start VMs by the count alone.
- Measuring every running VM before each placement to rank them by memory: a request to every guest per placement.
- A setting per device: rule E-78 point 2.
