# ADR-2928: A device takes work by what is really free on it

Status: Accepted (2026-12-26), on the owner's decision of that day (intern#800, V1 and V2).
It amends [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (D3, D15 and the addendum of 2026-12-19, points 2 and 3): no worst case and no sum of nominal disks decides on any class.
It amends [ADR-819](819-one-load-score-per-device.md) (section 5), [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md) and [ADR-1284](1284-the-least-strained-device-first.md): no slot, pool VM or number of waiting VMs decides.
It amends [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (D-2020-15, ML-22): the free figure still orders devices, but no expected work VM is asked for beside a session.
[ADR-539](539-runner-vms-never-run-out-of-disk.md) stays: a device whose disk runs short takes no new work.
Amended by [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (2026-12-26): decision 4, a session joins a running session VM of its workgroup and program first, and only a new or restarted VM is asked for.
Amended by [ADR-4588](4588-resting-sessions-give-way-and-a-start-waits-for-room.md) (2026-12-30): decision 11, a start still `requested` whose device has no room for it goes back to the queue as after a refusal.
Narrowed by [ADR-5880](5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (2027-01-02, rule [E-113](../KONZEPT.md#e-113)): decision 9, the runner's last check concerns the start of a VM alone, and the hub's own check counts what that check counts.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-84](../KONZEPT.md#e-84)
- Deviates from DESIGN.md: no
- Summary: Every device that must start a VM is asked the same question: do its really free CPU, its really free RAM and its really free disk hold this VM?
  No number of slots, sessions or VMs decides, and no worst case is assumed.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On 2026-12-26 at 14:38 UTC 94 sessions waited, some for 35 minutes, while every device had CPU, RAM and disk free.
- In one log line 11 of 12 candidates were `full`.
  One device had 1503 GiB of disk and 319 GiB of RAM free, but only 442 GiB of room, because all its disks together could take 1061 GiB more.
- The largest session VM really held 15.8 GiB of its 60, and the largest rise within 30 minutes was 5.9 GiB.
- A device with a running VM of the workgroup was asked less than one without, so two devices with the same free resources answered differently.
- A session placed on a device without ever getting a VM kept its room reserved for as long as it hung.
- The owner: "es darf keine Anzahl Plätze frei haben, wir haben CPU, RAM und Speicher frei, nicht Plätze, sowas darf es nicht geben" (V1).

## Decision

1. **CPU.**
   The device's cores times the share its fresh load measurement leaves free hold the VM's cores.
2. **RAM.**
   The measured free RAM beyond the host's reserve, less the RAM its queue waits for and less what the hub promised since the measurement, holds the VM's RAM.
   The sum of what the VMs were promised bounds nothing.
3. **Disk.**
   The measured free space of the container, less a reserve and less what the hub promised since the measurement, holds what the VM takes at its start.
   The reserve is a tenth of the container, at least 20 GiB.
   A start is charged with the VM's nominal disk, at most 16 GiB; the build of an image fills its disk and is charged with all of it.
   What the disks could still grow to decides nothing.
4. **The same for everybody.**
   Every device that needs a new or a restarted VM for the work is asked for the room of that VM.
   A session that joins a running session VM of its workgroup and program is asked for no VM: the free room of that VM decides ([ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
   Every promise counts for every workgroup alike, and so does a refusal of the device, until its next heartbeat.
5. **No count.**
   `vm_slots_free`, `vm_slots_total`, `pool_ready`, `sessions_per_vm`, `vms_max` and `vms_queued` decide no placement: not of a session, a work VM or a test run, and since DFXswiss/agent#3013 not of a central build or a placed CI check either.
   The build of a VM image, the refill of the warm pool and the order of the devices to assign read RAM and disk as well.
   The counters of VM slots and the two limits are neither reported nor shown any more: DFXswiss/agent#3088 took them out of the heartbeat, the API, the metrics and the views (`contracts/changes/VM-SLOTS.md`, with what is left for its step 2).
   A runner that reports no free RAM is named as that (`unreported`), never as short of slots.
   The number of live image builds on a device decides nothing either; the whole hub keeps at most 256 live, as many as the answer that hands them to a device names.
6. **A promise ends.**
   A central build counts from its placement until the device measured after it first sampled the build's VM, both by the device's own clock.
   The build of a VM image counts with its cores, like its RAM, until a heartbeat after its VM started.
   A placed session that needs a new VM, or a stopped VM it restarts, reserves room for at most 120 seconds after its placement (`diskroom.PENDING_SECONDS`).
   After that the hub's watchdog gives the session to another device.
7. **Strain orders, it never refuses.**
   A device whose RAM is short, whose queue waits for RAM or whose disk holds no work VM comes after the others.
   When all are so, all stay eligible.
8. **The log says why.**
   The placement log names on every full device what is short, the need and what is free: `full(cpu …)`, `full(memory …)` or `full(disk …)`.
9. The runner's last check before a clone computes the same room with the same constants, and it gives unused VMs back before the reserve is used up.
   Running work is never ended.
   Since DFXswiss/agent#5891 (ADR-5880) the hub counts for a session VM all the runner counts: the host share of every VM (208 MiB) and the disk of the VMs the device is starting.
   A refusal reaches the hub with its figures and is stored, and no such VM is ordered there again until the device reports other figures (`contracts/changes/VM-REFUSAL.md`).
10. The placement of a waiting child session never waits for the global audit lock (ADR-2964).
11. **A start that gets no VM goes on elsewhere**, main session and subagent alike (addendum of 2026-12-26 to [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)).
    The runner announces `start.confirmed`: it opens a session only after the hub took its `vm_ready`, so nothing the hub ended runs later.
12. **The parent's device is no exception.**
    A subagent placed after its registration goes to any device with room, its parent's included, once that runner announced `subagent.beside`.
13. **The most urgent task first.**
    Waiting sessions are placed by the urgency of their task, then by age.
14. **The shown reason is the last judgment.**
    A waiting subagent names why the scheduler placed it nowhere, and nothing while no pass could judge it.

## Consequences

- The sum of the nominal disks may exceed the device.
  If many disks grow at once, the reserve is what is left; the stop of new placements and the space the runner gives back hold it.
- The hub needs no new counter: the runners of today are judged by this rule as soon as the hub runs it (`contracts/changes/DISK-FREE.md`).
- A figure a device does not report is not judged and never guessed.
- A second session of a workgroup is asked for a new VM only where no running session VM of its program can take it ([ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
- A central build and a placed CI check are asked for their own size (`agent_hub.capacity.single`).
  Before, both needed one free VM of the pool's size, so a device with room for a VM of one core but not for one of four refused it.
- A build or check with as many cores as the device has is placed only while the device's CPU is idle.
- A central build on a runner whose samples name no purpose or assignment counts beside the measured figures for as long as it builds, so such a device takes less, never too much.
- Three numbers stay, because none of them stands for RAM, CPU or disk.
  The isolation accounts of the work VMs are one macOS account, SSH port and packet filter rule per VM; [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) removes them, and until then their number follows the smallest work VM (ADR-059 addendum 4).
  macOS allows two macOS VMs per device by its licence.
  At most two warm VMs are cloned at the same time, and one VM per core starts at the same time, because the start itself has a time limit.
