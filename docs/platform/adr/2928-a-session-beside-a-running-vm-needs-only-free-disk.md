# ADR-2928: A session beside a running VM needs only disk that is really free

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (addendum of 2026-12-19, points 2 and 3) for a session beside a running VM of its workgroup.
[ADR-539](539-runner-vms-never-run-out-of-disk.md) stays: a device whose disk runs short takes no new session.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: A session that goes into a running VM of its workgroup is placed by the free disk less a reserve.
  Neither a new session VM nor what every disk could take at most is asked for.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On 2026-12-26 sessions waited while every device had CPU and RAM free: in one log line 11 of 12 candidates were `full`.
- One device had 1503 GiB of disk and 319 GiB of RAM free, but only 442 GiB of room, because all its disks together could take 1061 GiB more.
- Smaller devices had 25 to 57 GiB of room and never took a session, because each one asked for a new session VM of 60 GiB and a work VM of 15 GiB.
- A session whose workgroup runs a VM on the device goes into that VM and needs no new one.

## Decision

1. Beside a running VM of its workgroup a session needs disk only for the work VMs it and the sessions placed before it let expect.
2. That disk must be really free: the container's free space, less what the hub promised since the measurement, less a reserve of a tenth of the container (at least 20 GiB).
3. A device the worst case still allows stays allowed; a session that needs a new or stopped session VM is judged by the worst case as before.
4. A runner that finds the running VM full and has no disk for another refuses, and the session goes to another device.

## Consequences

- The hub alone changes: no contract, no migration and no new runner version.
- The runner's own checks before a clone and before a work VM stay, so a work VM may wait for disk although its session runs.
- Sessions that need a new session VM still wait on the worst case.
  The runner's figure of what its disks are expected to take ends that; it is a pull request of its own.
