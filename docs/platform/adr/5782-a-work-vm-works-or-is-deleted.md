# ADR-5782: A work VM works or is deleted

Status: Accepted (2027-01-02) · Decision of the owner.
It amends addendum 4 of [ADR-059](059-work-vm-on-request.md) and the keep time of [ADR-820](820-a-device-decides-nothing.md) for the work VMs of a device.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-84](../KONZEPT.md#e-84)
- Deviates from DESIGN.md: no
- Summary: The runner deletes a work VM wherever it stopped one until now; no work VM is kept stopped with its disk.

(Numbered after its pull request, `adr/README.md`.)

## Context

- An idle work VM was stopped and kept its disk for `decisions.idle.workvm_keep_stopped_s`, 24 hours by default, so that work its session had not brought back was not lost.
- On 2027-01-02 three runner devices with a disk of 245 GB and 25 slots each were 83 to 85 % full.
  They held 59 stopped work VMs, every one of them used within the 16 hours before, and deleting these gave back 34, 39 and 13 GiB.
- Nothing else on those devices was unused: the golden images that were not current each had a VM.
- The rule of the owner: a work VM either works or is deleted, and it is never stopped to be kept.

## Decision

1. **A stop is a deletion.**
   Wherever the runner stopped a work VM of its own device (`WorkVms.stop`: idle, a session that ended or was suspended, memory given to a workgroup VM, a restart), it deletes the VM with the reason of the stop.
   The conditions of the stop stay: a VM with a call or a job in progress is left alone as before.
2. **A VM on another device ends with its placement.**
   The source no longer asks the hub to stop the VM and keep its disk; it ends the placement, and the target deletes the disk.
3. **What is unsaved goes with the VM.**
   The look for unsaved work still runs before the deletion, and the log line `runner.workvm stop_deleted` names what it found (`unsaved=<cause>`), but nothing keeps the VM for it.
   A session brings back what it needs with `workvm_sync` before it leaves the VM idle for `decisions.idle.workvm_s`.
4. **A stopped work VM that still exists is deleted by the next idle pass**, without a keep time: the ones that exist when a device takes this version, and the ones a failure still leaves stopped (an instance that ran no more, a start that failed, an end by the boundary guard).
   The state `stopped` stays in the store for these, as a step before the deletion and never as a place to stay.
5. **Two cases keep their rule.**
   The disk of a placement on its target goes on the hub's word only, as before, and no stopped VM is deleted while the network boundary does not hold or the volume of the slot homes is away: both are faults of the device, and the deletion follows when they end.
6. **`decisions.idle.workvm_keep_stopped_s` no longer delays a deletion on the device.**
   The hub still stores and sends it, and the target of a placement still reads it for a disk the hub keeps.

## Consequences

- The next call of a task after an idle time gets a new VM from the ready image with the session's workspace, as after a deletion for age before.
  What the task installed or wrote outside the workspace is not there any more.
- The resume of a stopped VM stays in the code for the VMs of point 4 and for runners of an older version that still stop one on another device.
- A device needs no disk for idle VMs; the disk figure of the work VMs follows the running ones.
- No feature switch: the rule holds wherever this version runs.
