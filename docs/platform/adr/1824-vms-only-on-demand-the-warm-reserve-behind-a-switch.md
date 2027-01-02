# ADR-1824: VMs only on demand; the warm reserve VMs behind a switch

Status: Superseded by [ADR-5856](5856-no-warm-vm-pool.md) (2027-01-02; proposed 2026-12-19): the warm pools, the switch `warm_vm_pool` and the field `warm_pool` are removed, and the text below stays as the record of what was built.
It amended [ADR-009](009-vm-start-under-ten-seconds.md) and its addendum (the fixed warm pool of one session VM per device) and the warm work VM pool of [13-work-vm.md section 7](../spec/13-work-vm.md).
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the warm pools (`POOL_SIZE`, `WORKVM_POOL_SIZE`) are the hub's `pool.session` and `pool.workvm`, sent in the device state's `decisions`.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-84](../KONZEPT.md#e-84), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: A device keeps warm reserve VMs - the warm session VM of ADR-009 and the warm work VMs - only while the hub's switch `warm_vm_pool` (`src/agent_hub/features.json`) is on.
  Off, a device creates a VM only for a request: it clones, refills and pre-starts no reserve, gives back the ready reserve VMs it still holds, and keeps goldens, work VM bases and every assigned VM.
  The hub names the switch in the device state (`warm_pool`); the runner reads an absent field as off.
  The pool code stays, so switching it on again restores the former behaviour with one line.

(Numbered after its pull request, `adr/README.md`.)

## Order of 2026-12-19

The order: switch off the existing reserve VMs (the `pool` VMs, one per device on twelve devices) and create VMs only on demand.
Keep the pool code, use the existing switch mechanism with a safe off default and one explicit line per environment, cover every other path that creates unused reserve VMs, and keep the change reversible.
Which environment has the switch on is the business of `src/agent_hub/features.json` alone (CONTRIBUTING.md).

## Context

- Two paths of the runner create VMs before any demand:
  - the warm session VM (`agent_runner.vm.pool.Pool`, the fixed `POOL_SIZE` 1 of ADR-009 addendum): `VmManager.refill` in the task `vm-pool` clones it after every assignment and every 60 s, also right after the daemon's start;
  - the warm work VMs (`WorkVms.pool_pass`, `WORKVM_POOL_SIZE` of the device, 1 by default): the daemon task of the work VMs starts them for work, test, browser and CI VMs of `POOL_CPUS` cores.
- No other path clones ahead of demand:
  - the golden and the work VM bases are images, not VMs that run; an own device builds its golden only on demand already (`vm.on_demand`);
  - a central executor keeps no warm VM (`VmEnv.central`, ADR-538 section 1);
  - the golden switch, the replace and rebuild passes and the reconciliation act on VMs that exist or were ordered.
- Before this change `pool_pass` returned before giving anything back when its size was 0, so a work VM pool made smaller would keep its entries.
- Rule E-76: the device decides nothing; the hub sends the result.
  The switches of the hub are versioned per environment in `src/agent_hub/features.json`, and a change of one switch is one line (CONTRIBUTING.md).

## Decision

### 1. The hub names the switch

- The feature `warm_vm_pool` of `src/agent_hub/features.json`; the file's own rule gives every environment its line.
- The device state names `warm_pool`, a boolean, from the switch of the hub's environment (`agent_hub.sessions.device_state`, `contracts/api/device-state.response.json`).
- `GET /v1/config` publishes the switch like every other one.
- No route, field or statement of the hub's requests is behind it: `warm_pool` is a constant of the hub's configuration, so the device state reads nothing more.

### 2. The runner follows the device state

- `agent_runner.vm.pool.warm_pool_named` reads the newest device state: `true` is on; `false`, a state without the field (an older hub) and any other value are off; no device state yet is unknown.
- A present value that is no boolean is kept off as well, never silently: the change is logged as `state=unreadable cause=decision_missing` and recorded as `unreadable` (`warm_pool_unreadable`, ADR-820 §4 and §5, as `test_rule` of ADR-1594).
- The session VM pool (`VmEnv.warm_pool`, `VmEnv.pool_size`):
  - on, it keeps `POOL_SIZE` warm VMs as before;
  - off, `refill` clones none, `take` hands none out (a session's VM is cloned on demand), and `purge` gives back every ready one;
  - unknown, nothing is filled and nothing is given back.
- The work VM pool (`Deps.warm_pool`, `WorkVms.pool_target`):
  - on, it keeps `WORKVM_POOL_SIZE` ready entries as before;
  - off, `pool_pass` starts none, `_from_pool` hands none out, and every entry is given back - not while the volume of the slot homes is away, where a deletion would count as done while its disk stays;
  - unknown, nothing is started and nothing is given back.
- Each change of the state is logged once: `runner.vm.warm_pool state=on|off|unknown|unreadable` and `runner.workvm warm_pool state=on|off|unknown|unreadable`, `unreadable` with `cause=decision_missing`.
- The seams default to off (`VmEnv.warm_pool`, `Deps.warm_pool`): a construction that names no switch keeps no reserve.
- The device settings `POOL_SIZE` and `WORKVM_POOL_SIZE` stay as they are; the switch decides whether they are used.

### 3. What stays

- Goldens and work VM bases: the clean-up keeps the current golden whatever the pool holds (`vm.golden_cleanup`); until 2026-12-26 it kept the previous one as well, and a slot kept its base after its VM ended (rule E-96, amendment of 2026-12-26).
- Every assigned VM: a warm VM that a session took is `assigning` and no longer `pool`, and the claim of `purge` takes only the state `pool`; a work VM pool entry that `_from_pool` assigned is no longer a row of the pool, and `_drop` deletes a VM only when its own removal took the row.
- Live work, checkpoints and suspended sessions: no session VM, work VM, checkpoint or session is touched.
- Placement, reuse and isolation: a workgroup's running VM is reused as before; a VM is cloned on demand exactly as when the pool is empty.

### 4. Races

- A warm VM that finishes its clone after the switch went off is a `pool` row, and the next `refill` (at most 60 s later) gives it back.
- A work VM pool entry that finishes its start after the switch went off is given back at once instead of becoming ready (`WorkVms._keep_started`).
- A session that takes a warm VM in the same moment as the drain gets it or does not: the state transition decides, never both.
- Concurrent cold demands each take their slot under the device's one admission as before.

### 5. Restart

- After a daemon start the runner has no device state until the first answer of the hub: the switch is unknown, so the switch neither clones nor deletes a warm VM.
- A warm session VM of before is kept by the reconciliation and stays until the hub named the switch.
- The work VM pool entries of the earlier daemon go with the first reconciliation of the work VMs, as before this change (13-work-vm.md §7); while the switch is unknown none is started again.
- With the switch off, the first device state gives back what is left; a restart, a reconnection, an upgrade and a recovery clone nothing ahead of demand.

### 6. No new runner version

- An older runner ignores `warm_pool` and keeps its warm VMs as before; the hub needs nothing from the runner to work, so the release raises no runner version ([KONZEPT E-89](../KONZEPT.md#e-89) applies only to a hub that needs something of the runner).
- The switch acts on a device once it runs the runner of this change.

## Rollout and rollback

- Rollout: the switch reaches an environment with the merge that releases that environment (`develop` to DEV, `staging` to STG, `main` to production, ADR-758), and acts on each device once its runner runs this change.
- Check on a device: `agent-runner pool status` shows `size=0 ready=0 refill=off warm=off` (the state the daemon applied last, `runner.sync_state` key `warm_pool`), `agent-runner status` shows `runner.status.pool size=0 warm=off`, the log shows `runner.vm.warm_pool state=off` and `runner.workvm warm_pool state=off`, and the heartbeat's `pool_ready` is 0.
- Check of the drain of the warm session VMs: their `vm_state` items end `deleted`, and the heartbeat's `pool_ready` is 0; goldens, bases and every assigned VM stay.
- Check of the drain of the warm work VMs, which report no `vm_state` item: the log shows `runner.workvm warm_pool state=off` and no further `runner.workvm pool_ready` line (a failed deletion logs `runner.workvm pool_delete_failed`), and `runner.status.workvm held=` of `agent-runner status`, which counts the slots of running work VMs and of pool entries, is no higher than the running work VMs.
- Rollback: the line of the environment in `src/agent_hub/features.json` set to true, through a pull request and the usual release of that environment; within a minute of the hub's next device state each device keeps its warm VMs again.
- No script, no loop of deletions and no device setting is part of the switch.

## Limits

- Without a warm VM a session's first VM, and a work VM of `POOL_CPUS` cores, is cloned on demand: its start takes the clone and boot time instead of the hand-over of ADR-009.
- A device on an older runner keeps its warm VMs until it runs this change.
- A warm VM a device still holds when the switch goes off is given back by the next pass, not at once.

## Tests

- `tests/platform/runner/vm/test_warm_pool.py`:
  - the reading of the device state, the default of the seam and the daemon's reading of its device state;
  - zero reserve at rest, and the switch on as before;
  - the drain that keeps assigned VMs and a warm VM a session takes in the same moment;
  - the cold clone instead of a leftover warm VM, concurrent cold demands, the first session and the reuse of its VM;
  - the restart before the first device state, off across a restart, and on again.
- `tests/platform/runner/workvm/test_manager.py`:
  - the default of the seam, zero entries at rest with a cold request, and concurrent cold requests;
  - the drain that keeps the work VM taken from the pool, and entries kept while the volume is away;
  - the pool held while the switch is unknown, an entry whose start ends after the switch went off, and on again.
- `tests/platform/runner/vm/test_pool_cli.py` and `tests/platform/runner/doctor/test_doctor.py`: `pool status` and `status` report the size and the state of the switch the daemon applied last (`warm=on|off|unknown|unreadable`).
- `tests/platform/runner/vm/test_warm_pool.py` and `tests/platform/runner/workvm/test_manager.py` also cover a value that is no boolean: kept off and logged as `decision_missing`.
- `tests/platform/runner/workvm/test_service.py`: the wiring from the device state.
- `tests/platform/hub/sessions/test_device_state.py`, `tests/platform/hub/device/test_state.py`, `tests/platform/hub/core/test_features.py`: the device state carries the switch off and on, and the feature is known.
