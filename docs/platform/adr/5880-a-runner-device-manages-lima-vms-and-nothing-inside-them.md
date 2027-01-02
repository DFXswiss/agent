# ADR-5880: A runner device manages its Lima VMs and nothing inside them

Status: Accepted (2027-01-02), on the owner's decision of that day (rule [E-110](../KONZEPT.md#e-110)).
This record draws the boundary between a runner device and its VMs and orders the steps that reach it; it builds nothing, and each step after the first is a later pull request.
It sharpens [ADR-820](820-a-device-decides-nothing.md) (section 3, the last lock) and [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (the launcher) by naming the one subject of a device.
It narrows decision 9 of [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) to the start of a VM.
It amends section 8 of [ADR-819](819-one-load-score-per-device.md): of the refusals kept there, `turn` and the room check of `vm.room` leave the device with steps 4 and 5.
Each of them carries its note of 2027-01-02, and each keeps describing the built state until the step that changes it is merged.

- [KONZEPT](../KONZEPT.md): [E-110](../KONZEPT.md#e-110), [E-76](../KONZEPT.md#e-76), [E-96](../KONZEPT.md#e-96), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-71](../KONZEPT.md#e-71), [E-84](../KONZEPT.md#e-84), [E-109](../KONZEPT.md#e-109)
- Deviates from DESIGN.md: no
- Summary: The software on the operating system of a runner device creates, starts, stops and deletes Lima VMs for the hub and reports them.
  Which VM a session runs in and whether a VM has room for it is decided by the hub and known inside the VM, never on the device; for want of room the device refuses only the start of a VM for which memory or disk is short; the licence limit of macOS VMs and the CPU answer for a VM that is no session VM stay as limits of the VM.
  The record names six ordered steps, none behind a feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

An agent session runs inside a Lima VM.
The runner on the operating system of the device nevertheless takes part in the life of each session: it picks the VM, judges the room of that VM and may hold a session back.
Rule E-76 already takes every decision off a device, and rule E-96 leaves only a launcher of VMs on macOS.
Neither names the subject of a device, so a check of the device on a session could still pass as its "last lock".

Read on 2027-01-02, on `develop` 170e69b4 and in the logs of production runner devices:

- The runner chooses the VM of a session itself.
  `VmManager.ensure_vm` (`src/agent_runner/vm/lifecycle.py`) orders the candidates, passes VMs over with a reason of its own (among them `full`, `disk`, `unmeasured`, `size`, `golden`, `cordoned` and `program`) and falls back to other VMs.
  Five ways end in it, three of them by a direct call: the start, the start set up again, the resume, the start of a subagent and the wake by a terminal (items SE-08, SE-09, SE-35, SE-39 and SE-52 of [runner-logic-inventory.md](../runner-logic-inventory.md)).
- The runner judges the room of a VM.
  `judge` (`src/agent_runner/vm/room.py`) reads the guest's figures, estimates the next session, keeps a reserve and applies thresholds, and it holds room for sessions in flight in its own memory (items VM-12 and VM-13).
- The hub sends a preference only.
  The desired state names a VM as `vm_id_pref`; the device may take another one, and the hub learns the outcome afterwards.
- The runner holds sessions back.
  A resume whose VM the runner judges full waits on the device with `vm_full`, and no transition tells the hub (items SE-35 and VM-10).
- The hub and the device calculate the start of a VM differently.
  The hub asks for the memory of the VM; the device's check adds a host share of 208 MiB per VM (`VM_HOST_MIB`, `src/agent_runner/vm/capacity.py`) and the VMs it is creating at that moment.
  Production devices refused starts the hub had placed on them, for memory (`need_mib=8400` for a VM of 8192 MiB) and for disk, and one refusal repeated in the log with unchanged figures.
  Which part of these refusals the different calculation causes and which part the age of the last report was not measured.
- The device refuses a placed start for three more reasons of its own (`src/agent_runner/vm/lifecycle.py`).
  It ranks the requests that compete on it and turns one away for its turn (`turn`, item SE-02 of package WP-LOAD).
  It gives up after 30 seconds behind another start of the same workgroup (`workgroup_busy`, item VM-60, which the inventory lists as staying).
  It refuses when no image is ready (`golden`).
- Two further refusals carry a reason the device did not measure.
  A start that waited 30 seconds for its turn to give room back is refused as `memory` without a new measurement (`_room_turn`, item VM-60).
  A session whose preferred VM the device passed over is refused as `room` when the hub named no size (`_need_size`).
- The paths named here are those found on 2027-01-02, and the list is not closed.

The effect is the one the inventory describes for each of these items: two devices with the same orders act differently, and the hub's picture of where sessions run and how full a VM is does not match the devices.

## Decision

### 1. The boundary

| Subject | Who decides | Who carries out | Who reports |
|---|---|---|---|
| A VM exists, runs, stops, is deleted | the hub | the device | the device |
| The size and the image of a VM | the hub | the device | the device |
| The hardware cannot hold a VM at this moment | nobody: it is a fact | the device refuses the order | the device, with figures |
| Which VM a session runs in | the hub | the software inside that VM | the software inside that VM |
| Whether a VM takes one more session | the hub, from the figures of the VM | the software inside that VM | the software inside that VM |
| A session starts, runs, ends | the hub | the software inside the VM | the software inside the VM |

The software on the operating system of the device appears in the first three rows only.
It holds no row about a session: it names no session in a choice, in a judgement, in a queue or in a refusal.

### 2. What the device keeps

- It carries out the orders of the hub about VMs: create with a size and an image, start, stop, delete.
- It measures the device and each VM from outside (memory, disk, load, the state of the hypervisor) and reports the raw figures.
- It refuses the order to create or start a VM when memory or disk is short at that moment; it does not turn a placed session VM away for its CPU ([ADR-819](819-one-load-score-per-device.md)).
  A Mac also refuses a macOS VM beyond the two its licence allows ([ADR-819](819-one-load-score-per-device.md) section 8, item SE-06); that limit concerns the VM and stays.
  For the start of a work, browser, test or CI VM the built state still answers for the CPU (`src/agent_runner/admission.py`, left unchanged by ADR-819 section 8); that is a limit of the VM as well, and this record does not change it.
  The refusal names the order, the measured figures and the figure the VM needs, and it reaches the hub at once.
- It keeps the checks that protect the device against a dishonest hub ([ADR-820](820-a-device-decides-nothing.md) section 3) and refuses an order that fails them.
- It refuses an order that is incomplete or malformed, for example one without the VM of its session ([ADR-820](820-a-device-decides-nothing.md) section 4).
  These two refusals weigh nothing: they say that the order cannot be carried out as it stands, never that a session should run elsewhere or later.

### 3. What leaves the device

- Every choice of a VM for a session, with its order of candidates, its reasons to pass a VM over and its fallbacks.
- Every judgement of the room of a VM for a session, with its estimate, reserve and thresholds, and the room held in memory for sessions in flight.
- Every hold of a session on the device: no session waits there for a VM, and no state `vm_full` is formed there.
- The override of the VM the hub named.

### 4. What the hub and the VM take

- The hub names the VM in every order that starts or continues a session: an existing VM by its ID, or a new VM with its size and image.
  An order without that name is refused by the device as incomplete (`decision_missing sessions.vm`), never completed.
- The hub holds the thresholds, the estimate and the reserve that say how many sessions a VM takes.
  It decides from the figures of the VM, which the software inside the VM reports to the hub itself ([ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), D-2020-7).
- The software inside a VM starts, runs and ends its sessions on the hub's orders.
  When it cannot take a session the hub sent, it says so to the hub with its figures, and the hub places the session elsewhere.
- The hub's own check before it orders a new VM counts what the device's refusal for want of room counts: the memory of the VM, the host share per VM and the VMs the device is creating.
  That refusal of a valid order is then reached only when the device changed after its last report.

### 5. The steps

Each step is a pull request of its own or several, and none is built behind a feature switch.

1. **The rule texts.**
   Pull request #5880: rule E-110, this record, the requirement row and the notes in the records it sharpens.
2. **The rules documents.**
   A pull request of its own adds the rule to `CONTRIBUTING.md` and `REVIEW.md` ([E-108](../KONZEPT.md#e-108)): a device-side check, choice or hold that names a session is a review finding.
3. **The hub names the VM, and the device stops choosing.**
   Packages WP-01, WP-06 and WP-07 of [runner-logic-inventory.md](../runner-logic-inventory.md), as far as they concern the VM of a session: the desired state carries the VM of every session and the orders about VMs, the device carries out exactly these, and the choice in `VmManager` with its fallbacks is removed (VM-09, VM-10, VM-11).
   The five calling places follow in the same step, so that none of them keeps overriding the hub (SE-08 and SE-09 of package WP-06, SE-35, SE-39 and SE-52 of package WP-07).
   A place that [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) removes first, the resume of a resting session, falls away with it instead.
4. **The room of a VM is judged at the hub.**
   The figures of a VM reach the hub, the hub holds the thresholds and the estimate, and `judge` with its constants and the held room leave the runner (VM-12, VM-13).
5. **One calculation for the start of a VM.**
   The hub's check for a new VM uses the figures of the device's refusal (section 4, last point), and the refusal carries the order and the figures.
   The hub stores each refusal and shows it with its cause.
   The three other refusals of a placed start leave the device in this step: the hub orders the starts on a device one after the other instead of the device ranking them (`turn`) and timing one out (`workgroup_busy`), and it orders a start only onto a device that reported a ready image (`golden`).
   Item VM-60 of the inventory changes its verdict from staying to moving in the same pull request, and with it the refusal as `memory` after a wait for the turn; the items VM-04, VM-05 and SE-02 of package WP-LOAD belong to this step as far as they refuse a placed start.
   Today the placement itself makes a device of an organization without an image build one, while a device of the platform builds by itself; before the hub orders starts only onto devices with a ready image, it orders that first image itself.
   The refusal as `room` for a missing size goes with step 3, where every order names its VM and its size.
6. **The guard.**
   The entries of these items leave the allow-lists in `tests/platform/runner_decisions/` (the files of WP-01, WP-06 and WP-07, and `stays.json` for VM-60, whose entries move in step 5), and each `ceiling` falls by the same count; `tests/platform/test_runner_decisions.py` reads them.
   A test proves for every calling place that the device takes the named VM and no other, and that an order without a VM is refused.

## Consequences

- Two devices with the same orders act the same: the place of a session is a row at the hub before anything starts.
- A VM that is full is known at the hub from the figures of that VM, so the hub stops sending sessions there instead of a device turning them away.
- A refusal of a valid order for want of room becomes rare and meaningful: it says that the device changed since its last report, and nothing else.
- The hub carries more: it keeps the figures of every VM and the thresholds, and it must decide within the bounds of its own response times.
- While step 3 is open, the built state keeps choosing on the device; it is listed under "Offene Abweichungen" of KONZEPT.md and is no permission.

## Not decided

- Whether the figures of a VM reach the hub only from the software inside the VM, or for a time also from the device's measurement from outside.
- How long the hub waits for a refused VM before it orders the session elsewhere.
- Whether a VM may return memory it does not use to the device while it runs; this was not examined.
