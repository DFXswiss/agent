# ADR-5782: A work VM works or is deleted

Status: Accepted (2027-01-02) · Decision of the owner.
It amends addendum 4 of [ADR-059](059-work-vm-on-request.md) and the keep time of [ADR-820](820-a-device-decides-nothing.md) for the work VMs of a device.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-84](../KONZEPT.md#e-84)
- Deviates from DESIGN.md: no
- Summary: The runner deletes a work VM wherever it stopped one until now; no work VM is kept stopped with its disk.

(Numbered after its pull request, `adr/README.md`.)

## Context

- An idle work VM was stopped and kept its disk for `decisions.idle.workvm_keep_stopped_s`, 24 hours by default, so that work its session had not brought back was not lost.
- A stopped VM keeps its whole disk, so idle VMs fill the disk of a device whatever the keep time is.
- The rule of the owner: a work VM either works or is deleted, and it is never stopped to be kept.

## Decision

1. **A VM that is not needed is deleted.**
   Wherever the runner stopped a work VM of its own accord (`WorkVms.retire`: idle, a session that ended or was suspended, a slot or memory given to another VM, an organization without credit), it deletes the VM with that reason.
   The guarded ends leave a VM with a call or a job in progress alone, as before: the idle pass, a slot or memory given to another VM, the end for a session suspended in the background, and the idle end of a VM on another device.
   An explicit pause and the end for an organization without credit end the VM whatever runs in it, as before.
   Because the deletion is final, the end of an idle VM and the end for a suspended session look again under the VM's lock, right before the VM is marked `deleting`: a call that began or ended since the look at the jobs keeps the VM, and so does, for a suspended session, a working session that may use it.
   The same look asks again whether a VM that gives its slot or memory away is still unused, so a session resumed meanwhile keeps its VM.
   Only a confirmed end is stored as `deleting`, because the sweep, the reconcile step and a restart finish such a row without another look.
   From the last look until the mark is stored, a new call is refused as one of a VM that is gone; a store that fails there, or a runner that ends there, leaves the VM running.
   A `workvm.request` that hands out the running VM and the pack of a deployment (`cloudflare.pages_deploy`) count as a call.
2. **A VM on another device ends with its placement.**
   The source no longer asks the hub to stop an idle VM and keep its disk; it ends the placement, and the target deletes the disk.
   When the target stopped the VM first, as after a restart of its runner, the source ends the placement too, unless a call is starting the VM again.
3. **What is unsaved goes with the VM.**
   No look for unsaved work runs before this deletion, and nothing keeps the VM for it.
   A session brings back what it needs with `workvm_sync` before it leaves the VM idle for `decisions.idle.workvm_s`.
4. **A stopped work VM that still exists is deleted by the next idle pass**, without a keep time: the ones that exist when a device takes this version, and the ones a failure still leaves stopped (an instance that ran no more, a start that failed, an end by the boundary guard).
   The state `stopped` stays in the store for these, as a step before the deletion and never as a place to stay.
5. **Two cases keep their rule.**
   The disk of a placement on its target goes on the hub's word only, as before, and no stopped VM is deleted while the network boundary does not hold or the volume of the slot homes is away: both are faults of the device, and the deletion follows when they end.
6. **`decisions.idle.workvm_keep_stopped_s` no longer delays a deletion on the device.**
   The hub still stores and sends it, and the target of a placement still reads it for a disk the hub keeps.
7. **The end of a VM never changes the scope of its session.**
   A main session that used a VM of its own keeps that scope when the runner ends the VM, also after a restart: its next command starts a new VM of its own, and a deployment or a file transfer says that no VM runs instead of taking the files of the task VM.
   The session returns to the task VM only when it says so, by a `workvm.request` of the task VM or a `workvm.release` of its own.
   One deployment takes all its directories from one VM.

## Consequences

- The next call of a task after an idle time gets a new VM from the ready image with the session's workspace, as after a deletion for age before.
  What the task installed or wrote outside the workspace is not there any more.
- `WorkVms.stop`, which stops a VM and keeps its disk, stays for the VM of a placement on its target, which the hub orders, and the resume of a stopped VM stays for those and for the VMs of point 4.
- A device needs no disk for idle VMs; the disk figure of the work VMs follows the running ones.
- No feature switch: the rule holds wherever this version runs.
