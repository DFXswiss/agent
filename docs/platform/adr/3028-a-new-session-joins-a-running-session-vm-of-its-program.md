# ADR-3028: A new session joins a running session VM of its program first

Status: Accepted (2026-12-26), on the owner's decisions of that day.
It amends [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (decision 4): a session VM on the device takes the next session of its workgroup and program, and only a new VM is asked for as a whole VM.
It amends [ADR-1872](1872-soft-target-of-open-sessions-per-session-vm.md) (decisions 5 and 6): the hub withholds no running session VM any more.
It amends [ADR-819](819-one-load-score-per-device.md) (sections 4 and 5), [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) and [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md): a device where the session joins a VM goes before the order and before the strain.
It amends [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) (sections 1 and 7): a child books a VM only when it needs a new one.
[ADR-112](112-test-workgroup-vm-per-task.md) and [ADR-1085](1085-vm-sizes-are-cpu-packages.md) stay: a test task has a VM of its own, and a VM of an old size takes no new session.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-84](../KONZEPT.md#e-84), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: A new session, a main session as well as a subagent, goes into a running session VM of its own workgroup and its own agent program that really has room.
  Only when there is none does it get a new VM, and only then is it charged the CPU, RAM and disk of one.
  The really free room of the VM decides, never a number of sessions.

(Numbered after its pull request, `adr/README.md`.)

## The rule

1. A new session, main session or subagent, goes into an existing session VM of its program first.
2. Session VMs are separated by agent program: a VM holds the sessions of one program and never of two.
3. A new VM is asked for only when no existing VM of that program can take the session.
4. A session that joins a running VM is not charged the RAM, CPU and disk of a whole VM.
   What it adds is judged by the really free room of that VM, never by a count of sessions.
5. The separation by workgroup stays: a session joins only a session VM of its own workgroup, and no VM is ever shared across workgroups.

## Context

- The hub asked every device for the room of a whole new session VM for every new session, also where a running VM of the workgroup had room.
- So sessions waited for a device with 4 free cores and 8 GiB of free RAM although the VM that would have taken them was running.
- Every child was booked with 8 GiB on its device until its VM was known, so a few children at once made a device look full.
- The runner put a session into any running VM of the workgroup, whatever program the sessions there ran.

## Decision

1. **The VMs a session may join** (`agent_hub.scheduler.sessionvms`).
   A VM can take a new session when all of this holds:
   - it is a session VM of the session's workgroup, and it is running;
   - it is of the session's program, or it holds no session;
   - it has the size of the workgroup's session VM (`session_vm_cpus`);
   - it has room by the formula of decision 3;
   - its device refused no session the hub named it for within the last 120 s (`REFUSED_FOR`);
   - its device does not report it outdated (decision 6 is the exception).
2. **The program of a VM** follows from its sessions that have not ended, the suspended ones and those on their way to it included.
   The program of a session is its own combination (`hub.session_combination`), else the pin of its task (`hub.task_combination`), else `claude-code`.
   A VM without such a session takes any program.
   A VM that holds two programs takes no new session until it holds one.
3. **The room of a VM** is one formula for the hub and the runner (`agent_hub.scheduler.sessionroom.takes`, `agent_runner.vm.room.judge`), with the same constants:
   - the VM reports no memory pressure: `some avg60` at most 0.1 % and `full avg60` 0;
   - its available RAM, less the RAM of the largest task on it, leaves the reserve: a quarter of its RAM, at least 2 GiB;
   - its load per core after one more such task is at most 0.85;
   - every session that is placed there and not measured yet keeps the RAM of the largest task, at least 512 MiB, and its load, at least 0.5.
4. **The figures** are the newest samples of the VM and its sessions (`hub.metric_latest`), at most 60 s old.
   A VM younger than 60 s without a sample is judged by its size and the sessions on it.
   Any other VM without a fresh sample takes no new session, because its room is not known.
5. **The order within a device**: the parent's VM of a child or the chosen VM first, then the fullest VM below the soft target of ADR-1872, then the least full one, ties by VM ID.
6. **What a session uses on a device**, the first that applies:
   1. a running VM it joins;
   2. a VM on its way: a session of the same workgroup and program was placed there within the last 30 s (`AWAIT`, the runner's `JOIN_WAIT_S`) and has no VM yet, and that VM still holds one more;
   3. a stopped VM of its program, which is restarted, or a new VM: the device's really free CPU, RAM and disk must hold it (ADR-2928);
   4. a running VM its device reports outdated, only where the device cannot hold a new VM.
      Such a VM drains for its replacement, so it is the last resort.
7. **Across the devices.**
   While a device offers a VM to join, the devices that do not are left out (`running_vm_elsewhere` in the placement log).
   A VM on its way comes next, then a stopped VM, then a new one; an outdated VM takes the session only where no device can hold a new one.
   This goes before the strain of a device: a session that joins a VM takes nothing of the device beyond what the VM holds already.
   A device whose starts keep failing, whose runner delivers prompts late, or that the attempt avoids offers nothing to join while another device is there.
   A device chosen by an operator goes before this point.
   Among the devices that are left the order of ADR-1452 decides.
8. **The hub names the VM.**
   Under the global audit lock it writes the joined VM with the device into `hub.session.join_vm_id`, so the next placement counts the session on that VM.
   The device state names it as `vm_id_pref` of the session, where no operator chose a VM.
   The field is a preference: the runner measures the VM and takes it when it has room, else it goes on in its own order.
9. **The bookings.**
   A session with `join_vm_id` reserves nothing on its device.
   The other sessions placed there without a VM reserve, per workgroup and program, the VMs that hold them: a new VM of 4 cores and 8 GiB takes 7 sessions before any is measured (`sessionroom.burst`).
   This number only sizes a reservation; a VM with a sample is judged by what it really has free.
   A child books by the same rule and at the real size of the workgroup's session VM.
10. **The runner keeps the programs apart** (`agent_runner.vm.lifecycle`).
    It passes over a VM, running or stopped, preferred or not, and a VM on its way, that holds a session of another program (`passed_over=<vm>:program`).
    The one exception is a session that resumes on its own VM.
11. **No VM is withheld.**
    `session_vm_order` names every running VM in `order` and sends `withheld` empty: first the VMs that are not crowded, then those crowded only by the target, then the rest.
    A crowded VM that has no room is refused by the room check, not by the order.
12. **Test workgroups** (ADR-112): every task has a VM of its own.
    Only a child joins there, and only its parent's VM, whatever its room.
    A child of another program than its parent joins none: it goes to another device and gets a VM of its own there ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-27 on a task of the second program).

## Limits

- The swap a VM uses and the free space of its own disk are not in the hub's samples.
  Only the runner judges them, when the session arrives; when it then refuses the session, the hub names that VM to no session for 120 s.
- The figures of the hub are up to 60 s old, so the runner may find a named VM full.
  The session then takes the runner's next step, which may be a new VM the hub did not count.
- A session on an outdated VM (decision 6, point 4) has no `join_vm_id` and is booked as one that needs a VM until its VM is known, at most 120 s for a main session.
- A VM that holds two programs from before this decision keeps its sessions and takes no new one until one program is left.

## Consequences

- A burst of sessions of one workgroup and program shares the VM that is being made instead of asking for one VM each.
- The sessions of a workgroup gather on the devices where its VMs run, as long as these have room; the spread of ADR-1452 applies to new VMs and to all other work.
- A placement reads the VMs in one statement, as before, and each placed session costs two reads more: its program, and the VMs of the chosen device.
- An older runner takes `vm_id_pref` as it is and does not separate the programs when it chooses a VM itself; a runner with this change does.
  No minimum runner version is raised.

## Rejected

- A limit of sessions per VM: only the really free room decides.
- One VM for several workgroups: the separation by workgroup stays.
- A VM for both programs: the owner's rule separates them.
