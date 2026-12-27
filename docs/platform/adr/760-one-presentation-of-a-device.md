# ADR-760: One presentation of a device, on the page "Devices"

Status: Accepted (2026-12-07)

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A device of an organization is shown once, as its card on the page "Devices" (bars and plain sentences).
  The card takes over what only the monitoring page showed of it (disk, network, uptime, prepared VMs, the drill-down to the VMs of the user's workgroups with their sessions and work VMs, the charts); the monitoring page keeps its warnings, the link to the unassigned entries and a link to the devices.
  One memory figure: the hub's bar, with the installed RAM the runner reports named beside it in words (no computed reserve, E-58).

Amends [ADR-642](642-every-view-in-one-place.md) §6 (the kept overlap "Devices and Monitoring") and
[06-web.md](../spec/06-web.md) §7.3 and §9.1.
(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-07, comparing the tab "Geräte" of the organization with the tab "Monitoring" of "Überwachung":
"hier ist etwas doppelt, das ist nicht profesionell, zudem ist die anzeige "geräte" viel besser".

Both pages listed the same devices in two layouts.
"Devices" showed each device as a card with bars ("18 of 28 GiB
memory in use", "CPU load 4.7 of 12 cores · limit 11"), presence, version, the capacity badge with its (i), details,
the VMs and the controls of an admin.
"Monitoring" showed them again as cards of labelled cells (CPU, memory, disk,
network, uptime, free capacity) with the buttons "VMs (n)" and "Charts".
ADR-642 §6 had kept both as "different things
of the same devices"; on screen they were the same devices twice, with the same facts in different words.

The memory said two different things for one device.
The card's bar is the hub's `memory_use`: what the host really
uses (`vm_stat`: active + wired + compressor; amended by ADR-953 decision 1: anonymous less purgeable + wired +
compressor) of the RAM above the device's reserve (`vm_memory_budget_mib`, the
installed RAM less the host's base need of 4 GiB); a Mac mini of 32 GiB shows "18 of 28 GiB".
The monitoring cell was
the same measurement against the whole installed RAM (`mem_limit_bytes` = `hw.memsize`): "18 GiB / 32 GiB (57.6 %)".
Both were right and neither said which total it meant.
"Free capacity" was a third wording of the same figure (the
budget less the use), the CPU cell a second CPU figure beside the bar (the load of `top` instead of the admission's
load), and the details "Memory: 32 GiB" and "Free disk" repeated what the cells said.

## Decision

1. **One place.**
   A device of an organization is shown on the page "Devices" only, as its card
   (`ui/screens/devices/DeviceCard.tsx`).
   The monitoring page renders no device: it keeps the warnings over everything
   the member sees (low capacity, memory alarms; a calm sentence while there is none), the quiet link "Not assigned
   (N)" and a link to "Devices".
   The subpage of the unassigned entries and the audit stay as they are.
2. **What the card shows**, each figure once: name, kind, presence, a stopped synchronisation, "Unreachable", the
   capacity badge with its (i), decertified; last seen, version and the age of the measured values (greyed when stale);
   the memory bar with "32 GiB installed; the bar counts the memory above the reserve the system keeps for itself" beside it (the runner's `memory_total_mib`; the client computes no reserve, E-58), the promise and the queue; the
   CPU bar; the disk bar ("10 GiB of 100 GiB disk space in use", the measured volume, only with the hub's `disk_share`); network, uptime and the prepared
   VMs as sentences; the capacity details that no bar names (the cores only without a CPU bar, the free disk only without
   a disk bar; the installed memory is never a detail, it always stands beside the memory bar); whom a platform device serves; the
   workgroups; "VMs of your workgroups (n)" and "Charts"; the controls of an admin.
   Amended 2026-12-26: the sentence beside the memory bar reads "32 GiB installed; the bar leaves out the reserve of the system", still visible.
3. **The drill-down.**
   "VMs of your workgroups (n)" opens the rows of the monitoring tree below the card in the same
   windowed list (ADR-086 §1): the VMs with their resources, memory inside and "Sessions (n of limit)", their sessions
   and work VMs, each with its charts.
   The former line per VM ("vm-… · Research · 3 of 16 sessions") is gone: the VM
   row says the same.
4. **Left out on purpose.**
   The sample's CPU figure and its "used / limit" memory are not on the card: the bars carry
   the hub's figures and verdicts, and the charts keep both series.
   "Free capacity" is gone: it is the rest of the
   memory bar.
5. **Rights.**
   Unchanged: the page needs `org:member`, the controls (add, assign, rename, unpair, unassign) are
   rendered only for those the verified log allows (06-web.md §7.3).
   The overview stays the hub's: a shared platform
   device shows its totals only.
6. **Kept, with the reason.**
   The platform overview `/platform/fleet` (platform admins, every device of the platform)
   stays as ADR-642 §6 says: another scope and audience.

7. **R-7.2 stays met.**
   "CPU, RAM, storage, network, runtime, reachability, state and free capacity are visible"
   holds on the card: CPU and RAM by the hub's bars, storage by the disk bar (or the free disk while the hub gives no
   share), network and runtime (uptime) as sentences, reachability as presence and "Unreachable", state as presence and
   a stopped synchronisation (the runner reports no other device state than `active` and `sync_fatal`), free capacity as
   the rest of the memory bar, the prepared VMs and the capacity badge with its (i); the history of each in the charts.

## Consequences

- `web/tests/ui/one-place.test.tsx` names the device views (`DeviceList`, `DeviceCard`) with their one module and the
  link from the monitoring page to "Devices".
- A device the overview lists but the verified log does not know is not shown, as before on "Devices"; its VMs are not
  among the unassigned entries either (the hub counts those).
- ADR-642 §6 no longer keeps "Devices and Monitoring" as an overlap.
