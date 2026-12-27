# ADR-1872: The hub orders the running 4-core session VMs by a soft target of 12 open sessions; measurements stay decisive

Status: Accepted (2026-12-19, the owner's order to place sessions on the 4-core, 8 GiB session VMs adaptively toward 12 open sessions, without a slot limit).
It keeps every gate of [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md) addendum 1, [ADR-539](539-runner-vms-never-run-out-of-disk.md) and [ADR-075](075-resource-choice.md) addendum 2: no fixed number of sessions per VM.
It follows [ADR-820](820-a-device-decides-nothing.md): the hub decides the order, the runner carries it out.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and DFXswiss/agent#3088 (2026-12-27, `contracts/changes/VM-SLOTS.md`): point 5 asks the device's free RAM, CPU and disk instead of a free VM slot, and the hub reads no `sessions_per_vm` of an older runner any more (point 7).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The hub decides, per workgroup of a device, the order in which its running 4-core session VMs take a new session and which of them it withholds, by a soft target of 12 open sessions and the newest samples of the VMs and their sessions, and sends the decision in the device state.
  The runner takes the VMs in that order, passes the withheld ones over and keeps its room check for every VM.
  The target never refuses a session, never starts a VM for the count alone and is never a limit.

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
- Rule E-76 (ADR-820): a device decides nothing - no choice, ranking, fallback or policy threshold on the runner.
- The hub already stores what the decision needs: the VMs of each device (`hub.vm`), their occupying sessions (`hub.session`, index `session_vm_occupying`) and the newest sample of every VM and session, with the memory inside a VM (`guest_mem_available_bytes`, `mem_reserve_bytes`, PSI, `load1`) and the memory of each session (`hub.metric_sample`).
  Since migration `20261223013000_metric_latest_values` these figures are also kept with the newest sample of each entity in `hub.metric_latest`.

## Decision

1. **The hub decides** (`agent_hub.placement.density`).
   With the device state of a device that has a session, the hub reads in one statement the running VMs of a package with a target on that device (`OPEN_TARGETS`: 12 for 4 cores and 8192 MiB), the count of their occupying sessions and the newest samples of each VM and of its sessions (at most 60 s old).
   It sends `session_vm_order`: per workgroup ID `{order, withheld}`.
2. **Open sessions**: the occupying sessions of a VM - neither ended nor suspended -, each main session and each subagent on its own; a starting or resuming session once (it has one row).
   A session placed on the device but not yet on a VM is counted on no VM: the runner's room check holds its room (`pending`) on the VM it is placed on.
3. **Crowded** (from the VM's newest sample), for one of these reasons:
   `pressure`, memory pressure, as the runner's gate;
   `full`, less than the reserve after one more largest task;
   `heavy`, 8 or more sessions of 400 MiB or more and less than one more largest task above the reserve after one more largest task, whatever its CPU;
   `dense`, at or above the target and less than 64 MiB per open session from the target on above the reserve after one more largest task (13 open ask 128 MiB, 16 ask 320 MiB, 20 ask 576 MiB);
   `load`, at or above the target and a load per vCPU above 70 % after one more session's share;
   `unmeasured`, at or above the target without a fresh sample (fail safe).
   The largest task sums the sessions of a task on the VM (main session and subagents together), as the runner's reserve does.
   The reserve is always the placement's: the larger of 2 GiB and 25 % of the VM's RAM, raised by a larger reserve a sample names but never lowered by it (`VmFacts.floor_mib`).
   The `mem_reserve_bytes` of a sample is the monitoring light's `VM_FREE_FRACTION` of 10 % (about 793 MiB of a 4-core guest's 7923 MiB), not the placement's reserve.
4. **Order**: the VMs that are not crowded, below the target the fullest first (one VM is filled toward 12 before another one is opened), then at or above it the least full first; ties by VM ID.
5. **Last or withheld**: a VM crowded only by the target (`dense`, `load`) follows the others in the order, so a running VM with room is taken before a cold start.
   A VM under real pressure or full of heavy work (`pressure`, `full`, `heavy`, `unmeasured`) is withheld while the device's free RAM, CPU and disk hold one more VM of the package or a pool VM of its cores is ready, so a stopped or new VM is started earlier; without one it follows the others.
   Within each group the VM with the most room above the reserve comes first.
6. **The runner carries it out** (`lifecycle.hub_vm_order`, 05-runner.md §3.3.3): the VMs of `order` first, then every other running VM of the workgroup by ID; `withheld` passed over in step 2.
   A VM of another size or of an older golden is passed over for that first, withheld or not, and keeps the last resort it has without the hub's order.
   While a VM is withheld, steps 3 and 4 stop no VM of another workgroup for a slot.
   When they give no VM for any reason (the slot the hub saw is gone, a clone or restart failed, a VM was set aside), the runner takes the withheld VMs in the hub's order through the room check (`_withheld_last`).
   When none of them has room and the refusal was for lack of capacity, steps 3 and 4 run once more as without the hub's order, eviction included (`_beyond_running`).
   So the hub's order never refuses or evicts a session the order by ID would have placed.
   Each VM still passes the room check before it is taken - the reserve after one more largest task, pending starts and held resumes, pressure, swap, load, disk, an unmeasured guest - and the size, golden and cordon rules stay.
   The preferences of step 1 (a resume's own VM, a pinned VM, a parent's VM) and the test workgroups' own VMs are not affected.
7. **What stays**: the hub's device choice (`agent_hub.scheduler`: least occupied eligible device; its fit counts no open sessions against the target, so no device is passed over for it), the device admission, checkpoints, resumes and moves.
   No session is moved, stopped, resized or evicted.

## What it means in numbers

For the 4-core package, with a largest task of 300-450 MiB and the median memory of the evidence:

- below 12 open a VM is filled before a second one is opened, as long as the room check passes;
- 13-16 open keep 650-1000 MiB above the reserve in the median and stay in the order;
- 17-18 open stay in the order while their sessions are light (a largest task of about 250 MiB and 2.9 GiB available);
- 20 open with about 2.6 GiB available (the sustained example) are `dense`: named last, after every VM with room below the soft signals, but before a cold start;
- the two low-memory samples of 2026-12-19 (16 open at 1934 MiB, 22 open at 1899 MiB) fail the runner's reserve and take nothing, before and after this decision; the hub names them `full`, also with the sample's 793 MiB reserve;
- 8-10 heavy sessions keep room for one more of them to grow: such a VM is withheld and a VM starts earlier.

## Observable difference to before

Two running 4-core VMs of a workgroup: `vm-0000000a` with 14 open sessions and 3.3 GiB available, `vm-0000000b` with 3 open and 6 GiB.
Before, the next session went to `vm-0000000a` (smallest ID, room check passed) and kept going there until its reserve gave out at about 20-22 open.
Now the hub orders `vm-0000000b` first (below the target), and the runner places the session there (`hub_order=1`).
A VM with 8 heavy sessions and little room above its reserve is withheld while the device can start a VM (`passed_over=<vm>:withheld`, then `reason=new_vm`); before, it took the session.

## Replay (synthetic, not a live measurement)

`tests/platform/hub/placement/test_density_replay.py` replays 400 arrivals per seed with the runner's room check and the hub's decision from samples with the real 793 MiB light, eight fixed seeds per workload (the original 1872 and 1873 first).
It shows the effect of the decision on VM starts and on how full and how heavy the VMs get; it places only on a VM whose room check passes, so it is no evidence of the runner's safety - that is tested with the real `VmManager` (05-runner.md §3.3.3).

| workload, start possible | starts develop | starts hub | starts while a withheld VM had room | max open develop / hub | max heavy develop / hub |
|---|---|---|---|---|---|
| light mixed (10 % heavy) | 16 | 16 | 0 | 20 / 19 | 6 / 8 |
| heavy mixed (70 % heavy) | 24 | 24 | 11, all `heavy` | 16 / 16 | 11 / 10 |

The first form withheld every crowded VM and started 3 VMs instead of 2 on the original light seed - one VM withheld as `dense`, one as `load`, both with room; naming them last removed it.
With room for only two VMs the heavy replay refuses 297 sessions by the hub's order and 299 on develop, the light replay none in either.
These are figures of a synthetic model; the PR claims no measured saving of the live fleet, which only production placements after the release can show.

## Tradeoff

- Light work packs a little denser below the target (at most 8 heavy sessions on one VM instead of 6 in the light replay), still within the plan of 8-10.
- Heavy work may start a VM earlier than develop did; the replay shows no more starts in total, but the earlier start is real capacity used sooner.
- The order is as fresh as the device state and its samples (15 s): between two device states the runner's room check alone protects a VM.

## Bounds

- One statement per device state of a device with a session, by the device's VMs (`vm_device`), the counts through `session_vm_occupying` and the figures of the newest samples by the primary key of `metric_latest`; no request to a guest and no statement per VM (ADR-1191: the route and each statement within 100 ms, measured at the hub).
  It reads no raw sample of `metric_sample` (migration `20261223013000_metric_latest_values`).
- The decision is as fresh as the device state the runner holds and the samples behind it (15 s); the runner's room check measures the VM again before every placement, so a stale order can only order, never place a session below the reserve.

## Version and rollout

- No minimum runner version: an older runner reads past the field and keeps the order by ID; an older hub sends none.
- Rollback: empty `OPEN_TARGETS` (or revert); the next device state names no order.

## Rejected

- The order, the crowded judgement, thresholds or a choice of the runner's own when to fall back (the first form of this change): rule E-76.
  What remains on the runner is the meaning of the hub's `withheld` list as the contract defines it (decision 6): it takes those VMs only when no stopped or new VM could be had, a physical fact it does not judge, and it never refuses or evicts what the order by ID would have placed.
- `sessions_per_vm` 12 or any count limit: it would refuse or start VMs by the count alone.
- Measuring every running VM from the runner before each placement to rank them: a request to every guest per placement.
- A setting per device: rule E-78 point 2.
