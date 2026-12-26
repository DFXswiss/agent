# ADR-2928: A device takes work by what its disk really holds

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (addendum of 2026-12-19, points 2 and 3): the worst case of every disk no longer decides on a device that reports the expected use.
[ADR-539](539-runner-vms-never-run-out-of-disk.md) stays: a device whose disk runs short takes no new work.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The runner reports what its disks are expected to take from what they really hold.
  The hub places by the free space less that figure and a reserve, and the runner gives space back before the reserve is used up.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On 2026-12-26 sessions waited while every device had CPU and RAM free: in one log line 11 of 12 candidates were `full`.
- One device had 1503 GiB free and 319 GiB of RAM free, but only 442 GiB of room, because all its disks together could take 1061 GiB more.
- The largest session VM really held 15.8 GiB of its 60, and the largest rise within 30 minutes was 5.9 GiB.
- A new session asked for a whole new session VM of 60 GiB, also when its workgroup already ran one on the device.
- A waiting child session was judged only when its pass found the global audit lock free, and under load it rarely was.

## Decision

1. The runner reports what its disks are expected to take (`contracts/changes/DISK-EXPECTED.md`).
2. The hub's room is the free space, less the expected use, less a reserve of a tenth of the container (at least 20 GiB), less what it promised since the measurement.
   A start is charged with at most 16 GiB until it is measured.
3. The runner's last check before a clone uses the same figures without the reserve, so it never refuses what the hub granted.
4. While the room beside the reserve holds no further start, the runner gives back one unused VM per round: a warm work VM, then a warm session VM, then the oldest stopped work VM.
   It fills no warm VM until there is room for two starts.
   Running work is never ended.
5. A session beside a running VM of its workgroup needs disk only for its work VM.
   If that VM is full and no other fits, the runner refuses and the session goes to another device.
6. The placement log names what is short on every full device, with the need and what is free.
7. A waiting child session waits for the global audit lock for at most 80 ms, before it locks any row.

## Consequences

- The sum of the disks may exceed the free space.
  If many disks grow far beyond the expected use at once, the reserve is what is left, and the space passes of point 4 and the stop of new placements are what holds it.
- A device with an older runner keeps the worst case, except for point 5.
- The slot counts that still decide in other places are removed by a pull request of their own.
