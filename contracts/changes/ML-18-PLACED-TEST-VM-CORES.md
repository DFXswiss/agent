# ML-18 – a placed test VM keeps its cores

Spec: `docs/platform/spec/13-work-vm.md` sections 12.0a and 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- No endpoint, field or schema changes.
- With `work_vm_anywhere` on and `placed_test_runs` off, the test VM of a `test.run` asks the hub for a start of the kind `work`.
  The hub exempts it from the one-core rule while the session's `test.run` runs (`agent_hub.capacity.starts`, `_test_running`) and places it with its cores, also on the caller itself.
  Since contracts/changes/ML-18-PLACED-VM-SCOPE.md only a start its source names the test VM is exempt, and only while that `test.run` runs.
  Since #4569 the hub places such a start only while `placed_test_runs` is on as well (`agent_hub.capacity.starts._held_test_vm`); with it off the test VM starts on its session's device, with its cores.
- The target of a placement no longer judges the one-core rule a second time: the size is the hub's decision (rule E-76, ADR-820).
  The session's device holds an ordinary work VM to the cap before it asks (`WorkVms.obtain`, `within_cap`), and the hub's admission caps the start (`agent_hub.sessions.work_cap.start_cap`).
  Before this change the target took every placement for a session's ordinary work VM and refused it `vm_size_invalid` above one core while `work_vm_one_core` was on, on every device.
  Since contracts/changes/ML-18-PLACED-VM-SCOPE.md the target holds an ordinary placed VM to the cap again, by the scope its order names.
- The target holds a placed VM to the bound it gives a test VM (`Settings.largest`, the device's hardware or the limit a person set for it), no longer to the default limit of work VMs (`workvm.max_size`, 8 cores), which the session's device applied to an ordinary one already.
  The hub offers a target only the sizes of its class and judges its free cores (`agent_hub.workplace.store.admit`).
  Since contracts/changes/ML-18-PLACED-VM-SCOPE.md this holds for a placed test VM only, and an ordinary placed VM has the bound of the work VMs again.
- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-4329.json`, of the kind `rule`), and `agent_hub.device.runner_version.KEPT_DISK_VERSION` rises from 141 to 179, the number of that raise file in develop's merge order.
  contracts/changes/ML-18-PLACED-VM-SCOPE.md raises it to 182.
  - A device whose runner is below 179 or unknown gets no placed work VM, new or resumed, and the hub places nothing for its sessions: they start their work VMs on their own device as with the switch off, the test VM of a `test.run` with its cores.
  - Where `work_vm_anywhere` is on (its environments: `src/agent_hub/features.json`), a device keeps the running and stopped placements it has until its runner is updated, as contracts/changes/ML-18-END-DECIDED-AT-HUB.md describes for a runner below the version.
  - A placement that has not started there yet is withdrawn and judged anew, so its start goes on elsewhere or on the session's own device.
  - A stopped one is resumed only after the update: until then the hub answers its resume `stopped` with `device_outdated`, the call that needed the VM is refused with that reason, and the disk stays.
- **Deploy order: the hub first, then the runners**, as for every release that raises the runner version and not `MINIMUM` (`docs/platform/runbooks/platform-release.md` section 1.2, ADR-1299 section 6).
  A hub of this change before the runners places nothing until a runner of 179 runs on both devices of a placement: its sessions start their work VMs on their own device, and the resume of a stopped placement is refused `device_outdated` until both devices are updated.
  A runner of this change at a hub of before takes a placed VM above one core, which that hub places only for a running `test.run`.
