# ADR-5856: The platform has no warm VM pool

Status: Accepted (2027-01-02), on the owner's decision of that day.
It supersedes [ADR-1824](1824-vms-only-on-demand-the-warm-reserve-behind-a-switch.md) completely.
It supersedes [ADR-009](009-vm-start-under-ten-seconds.md) in part: its warm pool and its addendum of 2026-11-26 (one warm session VM per device).
It amends every other ADR that has a device keep, take, refill or count a warm VM (`adr/README.md`).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-84](../KONZEPT.md#e-84), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: No device keeps, clones, refills or pre-starts a VM before something asks for it, and every VM is created on demand.
  The code of both warm pools, the switch `warm_vm_pool` and every figure of a pool are removed, and no switch takes their place.
  A runner deletes the reserve VMs it still finds at its start, and the counters an older runner sends are accepted and dropped.

(Numbered after its pull request, `adr/README.md`.)

## Context

A device could hold two kinds of VMs that nobody had asked for:

- the warm session VM of ADR-009, one per device, which a new session took instead of a clone;
- the warm work VMs of [13-work-vm.md section 7](../spec/13-work-vm.md), which a request of exactly their size took.

ADR-1824 put both behind the switch `warm_vm_pool` and kept their code, so that one line could bring them back.
With the switch off a device creates every VM on demand, and that is how the platform runs in every environment.

What was left of the pools had a cost and no use:

- The runner carried a second way to every VM, with its own refill, health check, clean-up, races and log lines.
- The hub stored, summed and served counters that were always zero.
- Pages, commands and documents offered a reserve that did not exist.

A work VM has one core ([ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md)), and a warm work VM had four.
So no ordinary work VM could have come from that pool, only a test, CI or login VM of exactly four cores.

## Decision

### 1. Every VM is created on demand

1. No device keeps, clones, refills or pre-starts a VM before a session, an operation or a check needs it.
   This holds for every kind of VM and for every device.
2. A session VM and a work VM are always cloned from their image when they are asked for.
   A running or stopped VM of the workgroup is used as before; it is no reserve, because it was created for that workgroup.
3. No page, command, contract field or document offers a reserve or describes one as existing.
   Records of the past keep their text (section 7).
4. The feature is removed and not switched off: no switch, setting or decision of the hub brings it back.

### 2. What is removed

- **Runner:**
  - the warm session VM pool, with its refill, its hand-over and the command `agent-runner pool`;
  - the warm work VM pool, with its refill, its hand-over and its fixed size;
  - the use of the hub's decisions `pool.session` and `pool.workvm`;
  - the heartbeat counters `pool_ready`, `vm_pool_cpus` and `workvm_disk_pool_mib`, the gauge `agent_runner_device_pool_ready` and the pool figures of `agent-runner status` and of the log;
  - the task name `vm-pool`: the task that looks after the session VMs is `vm-upkeep` now.
- **Hub:**
  - the switch `warm_vm_pool`, in the versioned configuration and in the answer of `GET /v1/config`;
  - the field `warm_pool` of the device state;
  - the answer `grant_yield` of the work start, which gave a start the disk of the caller's warm VMs; the column `hub.work_start.yield_pool` stays and is no longer used;
  - the estimate for a start from the pool: a new VM always has the estimate of a clone;
  - every pool counter, the group `pool` and the VM kind `pool` in the answers about the fleet, the monitoring and the devices.
- **Web:** the line about ready warm VMs and the group of reserve VMs on the fleet page.

### 3. The contract keeps the old forms as tolerated input

The contract follows the path of `contracts/changes/VM-SLOTS.md`; the note of this change is `contracts/changes/ADR-5856.md`.
Removing every field in one step would break three things.

- **An older runner.**
  The hub closes the connection of a device whose heartbeat names an unknown counter, and a released runner still sends `pool_ready`.
  The counters `pool_ready`, `vm_pool_cpus` and `workvm_disk_pool_mib` therefore stay in `common.json#/$defs/capacity` as tolerated counters: optional, checked, dropped by the hub and never served.
  `workvm_disk_reclaim_mib` is no pool counter: it counts the disks of stopped work VMs and stays in use.
- **The decisions of an older runner.**
  A released runner sets up no work VM service without the hub's decision `pool.workvm`, and without `pool.session` it holds on to its leftover reserve VMs.
  The group `pool` of the hub's `decisions` therefore stays in the device state with the fixed values `{session: 0, workvm: 0}`.
  The hub reads past a stored value, refuses a new one with `400`, and a runner of this change does not read the group.
- **Stored signed entries.**
  The enrolment of a device and the log entry `device_certify` are signed with the capacity in them, and every stored entry has to verify for ever.
  The signed form `capacity_signed` is therefore unchanged.
  A runner keeps signing `pool_ready` with the value 0, and nobody reads it.

The VM state `pool` stays a valid state of a report and of a stored row, because an older runner may still send it and the history holds it.
The fleet shows such a VM as a running VM of kind and group `agent`, without organization or workgroup, with 0 sessions and never active.
So a VM that exists does not vanish from the list, and none is shown as a reserve.
No migration changes a stored row, and nothing the hub received is deleted ([E-66](../KONZEPT.md#e-66)).

### 4. The reserve VMs a device still holds

On every start the runner deletes the reserve VMs it finds and frees their disk:

- **Session VMs in the state `pool`** (`VmManager.reserve_pass`, in the task `vm-upkeep` right after the start reconciliation).
  Each row becomes `deleted` and its report to the hub enters the outbox in one transaction (`VmEnv.claim_reserve`), and then its instance goes.
  So a daemon that ends in between loses no report: the next start claims the row again or sends the item.
  A failed deletion is tried again in every later round, and after a restart the reconciliation finishes it.
- **Entries of the former work VM pool** in `runner.workvm_pool` (`WorkVms.reconcile`).
  Each entry goes first and then its instance; an instance that Lima could not delete goes later as an orphan.
  While the volume of the slot homes is away nothing is deleted, and the next round tries again.

Neither needs a decision of the hub about a pool, nor a device state that names a switch.
The work VM service that does the second is still built from other decisions it requires: `workvm.max_size`, `idle.workvm_s`, `idle.workvm_keep_stopped_s` and `queue.workvm_s` (`src/agent_runner/workvm/service.py`).
The table `runner.workvm_pool` stays for this clean-up.

Everything else stays: goldens, and every VM that is assigned to a workgroup, a session, a task or a check, with the clone base of its slot.
The clone base of a slot that held only a reserve VM goes with that VM.
A reserve VM holds no data of a workgroup, so its deletion loses nothing.
The clean-up runs on every start and not once, so a device that was switched off for a long time is cleaned as well.

### 5. Older runners

What a device does with its reserve depends on the version of its runner:

- **A runner of this change** has the version of the raise file `PR-5856.json` (kind `vm`).
  It reads no decision about a pool and deletes the reserve VMs it finds on every start (section 4).
- **Version 7 or later:** the runner takes the absence of `warm_pool` as off, keeps no reserve and gives back what it holds.
- **Version 6:** the number does not tell whether the runner knows `warm_pool`, because runners of version 6 were released both before and after ADR-1824.
  One from before ADR-1824 keeps its warm VM until it is updated.
  No order of the hub makes it give that VM back for good: `grant_yield` freed the disk for one start only, and the runner then refilled.
  The fleet lists that VM as a running agent VM without a workgroup, next to the version of the runner.
- **Below version 6, or unknown:** the device gets no work and is shown as `below_minimum_version`.

The minimum runner version stays 6:

- Version 7 is a raise of the kind `rule`, and the minimum never rises to one ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
- The next raise of the kind `vm` is version 19 ([ADR-820](820-a-device-decides-nothing.md)).
- A release that raises the minimum updates its runners before its hub ([ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md), section 6), and this change needs its hub first (section 6).

A later change raises the minimum to 19, once this one is released and every device in use runs version 19 or later.

### 6. Roll-out

1. The hub and the web client go first, together.
   They accept the heartbeat of every runner, with and without the pool counters.
2. The runners follow.
   A runner of this change against an older hub would be refused for the missing counter, so it never goes first.

The raise file `PR-5856.json` gives a runner of this change a version of its own, so the device list shows which device has it.
The minimum runner version is not raised ([E-89](../KONZEPT.md#e-89)), for the reasons in section 5.

Going back is a pull request that reverts this one, not a setting.

### 7. Records of the past

Acceptance evidence, measurements and the decisions of finished work packages describe what was built and measured at their time.
They keep their text, and a figure of a start from the warm pool in them is a figure of the past.

## Limits

- Every first VM of a workgroup and every work VM takes the time of a clone and a boot.
  ADR-009 measured 4.3 to 6.0 s for it, inside its bound of ten seconds, which stays.
- A burst of starts is bounded by the free RAM, CPU and disk of the devices, and no start gets ahead by a VM that is already running.
- Until every device runs this change, a stored row or a heartbeat may still name a reserve VM; the fleet then shows it as in section 3.

## Alternatives considered

- **Keep the code behind the switch**, as ADR-1824 did: rejected, because every change of the VM start had to keep a path working that nothing used.
- **Remove the contract fields in one step:** rejected for the reasons of section 3.
- **Delete the reserve VMs by a script or by hand:** rejected, because a device that is offline at that moment would keep them.

## Tests

The tests of the two pools go with their code.
What stays covered or is added:

- a session VM and a work VM are cloned when they are asked for, also when several are asked for at once;
- a start of the runner deletes the reserve VMs of both kinds and keeps goldens and assigned VMs with their bases
  (`tests/platform/runner/vm/test_reserve.py`, `tests/platform/runner/workvm/test_manager.py`);
- the hub learns of every deleted reserve VM, also when the daemon ends during the clean-up
  (`tests/platform/runner/vm/test_reserve.py::test_a_daemon_that_ends_between_the_claim_and_the_report_reports_at_the_next_start`,
  `tests/platform/runner/vm/test_vm_tasks.py::test_a_claimed_reserve_vm_has_its_report_in_the_outbox`);
- the hub accepts a heartbeat with and without the pool counters, drops them and serves none;
- the device state names no `warm_pool` and always both decisions of `pool` with 0, and a write of `pool` is refused;
- the fleet shows a VM an older runner reports in the state `pool` as an agent VM without a workgroup;
- a signed entry with `pool_ready` still verifies in the hub, the runner and the web client;
- the fleet page shows no reserve.
