# ADR-4588: Resting sessions give way to waiting ones, and a start waits for room in the queue

Status: Accepted (2026-12-30), on the owner's order of that day to repair the starts that hang.
It amends [ADR-820](820-a-device-decides-nothing.md): the hub names shorter idle times while sessions wait for room.
It amends [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (decision 6, point 2): the wait for a VM on its way counts from the oldest session that waits for it.
It amends [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (decision 11): a start that only lacks room on its device ends as a refusal, not as a stall.
It amends [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md) (addendum of 2026-12-11): a placed test run or work VM asks a device with repeated start failures last.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: When the devices are full, sessions that rest give their VM back within minutes, no session waits for a VM that does not come, and a start without room waits in the scheduler's queue instead of failing.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On 2026-12-30 new sessions hung for lack of a VM, while more than half of the running session VMs were held by sessions that rested.
- A session is suspended 30 minutes after its last turn, and its VM is stopped after 30 more minutes without use, also while other sessions wait.
  Under pressure a device stops only an unused VM of another workgroup, so where all work runs in one workgroup nothing gave way.
- A session placed on a device without a VM was awaited there for 30 seconds, and each session that joined it was awaited itself.
  So under a steady stream of starts the VM on its way never ended, although it never came: sessions gathered on a full device, and the devices that would have needed a new VM were left out.
- A placed session without a VM ended `stalled` after minutes, also when its device had no room for it.
  That counted as a start failure of the device.
- A placed test run or work VM left a device with repeated start failures out before the room of the others was tested.
  So the hung starts of sessions took the largest devices out for test VMs: these waited for devices without free memory, while the devices left out had plenty.

## Decision

1. **Resting sessions give way.**
   While a session waits for want of capacity in a workgroup a device serves, the hub sends that device `idle.session_s` and `idle.vm_s` of at most 300 seconds (`agent_hub.device.decisions.PRESSURE_IDLE_SECONDS`).
   The stored values stay as they are, a shorter one is kept, and they apply again once no session waits.
   The runner reads both at each use, so a change takes effect with its next device state, at most 30 seconds later.
   What a session protects from the suspension today protects it still: an open prompt, a person's terminal, the main orchestrator.
2. **A VM on its way is awaited once.**
   The 30 seconds (`sessionvms.AWAIT`) count from the oldest session of a program that waits on the device without a named VM.
   After them no further session joins it, and the device is judged by its real room.
3. **A start that only lacks room goes back to the queue.**
   When a session is still `requested` after 2 minutes and its device has no room for a VM now, the watchdog ends the start `failed` with `capacity_exhausted`, as the device's own refusal, also while no other device has room, and the attempt of a refusal follows.
   A main session without a prompt gets no such attempt; the platform's own next attempt follows with the same reason, so this start counts as no failure either.
   It goes to a device with room or waits bound to none, and it counts as no start failure.
   One in `vm_assigning` keeps its times and ends `stalled`, a start failure of its device: the device took it up instead of refusing it, and the session's own VM may be what fills the device.
   A session that joins a running VM needs no room, and an older runner may still start what the hub ended: both are judged as before.
4. **A test VM or work VM goes where there is room.**
   A device with repeated start failures comes after every other one and is not left out (`agent_hub.scheduler.core.failing_last`), as a device with a delayed runner already does.
   It takes the VM when no other device has the room for it.
   A new session, a move and a child still leave such a device out while another one is eligible.

## Consequences

- A session that rested gets its VM back with its next prompt, which takes as long as a resume does, and on a full device it may move to another one.
- A start that waits for room now shows `capacity_exhausted`, the reason that makes the devices give idle VMs back.
- An older runner reads the idle time of sessions once at its start; it takes the shorter time for its VMs only.
  The runner raise `ADR-4588` names it.
- A main session that waits for a subagent or an operation is suspended sooner too, and its wake then needs room for its VM.
  The runner tries that wake for an hour (`agent_runner.pings.wake.WINDOW_S`); on a device that stays full longer, the session sees the end with its next prompt.
- A test VM or work VM may be placed on a device that really is broken once the others are full; the device's refusal or silence holds that device back for the ticket for a minute, as before.
- The device state reads whether sessions wait in the statement of the decisions, by the partial indexes of the waiting sessions.

## Amendment of 2026-12-31: a shorter idle time restarts no runner

- With the first release of this decision every runner restarted itself up to three times an hour.
  Its step `decisions` restarted the daemon for any changed value, and the two idle times changed whenever sessions began or ceased to wait.
  Each restart ended the sessions that were starting on the device, although no decision had changed.
- The runner takes a new `idle.session_s` or `idle.vm_s` without a restart (`agent_runner.decisions.READ_AT_USE`) and announces `idle.live`.
  Any other changed value restarts it as before, because the areas read it when they start.
- The hub names the shorter times only to a device that announced `idle.live` (`contracts/changes/IDLE-LIVE.md`).
  An older runner gets the stored times until it is updated, so point 1 begins there with the new runner.
  This replaces what the consequences say about an older runner.

## Rejected

- A shorter idle time for good: a person who answers after ten minutes would wait for a resume also while the devices are empty.
- Stopping a VM whose sessions work: running work is never ended.
- A device that evicts VMs of its own workgroup by its own rule: the hub decides (E-76).
- A longer limit for `stalled`: it would only prolong the wait on a device that has no room.
- A bound of VMs by cores: neither the hub nor the runner counts VMs or their cores, the hub weighs the measured use of the CPU, so there is no such bound to raise.
