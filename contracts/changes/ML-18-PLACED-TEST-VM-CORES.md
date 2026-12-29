# ML-18 – a placed test VM keeps its cores

Spec: `docs/platform/spec/13-work-vm.md` sections 12.0a and 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- No endpoint, field or schema changes.
- With `work_vm_anywhere` on and `placed_test_runs` off, the test VM of a `test.run` asks the hub for a start of the kind `work`.
  The hub exempts it from the one-core rule while the session's `test.run` runs (`agent_hub.capacity.starts`, `_test_running`) and places it with its cores, also on the caller itself.
- The target of a placement no longer judges the one-core rule a second time: the size is the hub's decision (rule E-76, ADR-820).
  The session's device holds an ordinary work VM to the cap before it asks (`WorkVms.obtain`, `within_cap`), and the hub's admission caps the start (`agent_hub.sessions.work_cap.start_cap`).
  Before this change the target took every placement for a session's ordinary work VM and refused it `vm_size_invalid` above one core while `work_vm_one_core` was on, on every device.
- The target holds a placed VM to the bound it gives a test VM (`Settings.largest`, the device's hardware or the limit a person set for it), no longer to the default limit of work VMs (`workvm.max_size`, 8 cores), which the session's device applied to an ordinary one already.
  The hub offers a target only the sizes of its class and judges its free cores (`agent_hub.workplace.store.admit`).
- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-4329.json`, of the kind `rule`), and `agent_hub.device.runner_version.KEPT_DISK_VERSION` rises from 141 to 179, the number of that raise file in develop's merge order.
  - A device whose runner is below 179 or unknown gets no placed work VM, new or resumed, and the hub places nothing for its sessions: they start their work VMs on their own device as with the switch off, the test VM of a `test.run` with its cores.
  - On `dev`, where `work_vm_anywhere` is on, a device keeps the running and stopped placements it has until its runner is updated; a placement that has not started there yet is withdrawn and judged anew, and a stopped one is resumed only after the update (`device_outdated` until then), as contracts/changes/ML-18-END-DECIDED-AT-HUB.md describes for a runner below the version.
  - On `stg` and `prd` the switch is off until #4319, so nothing is placed there and nothing changes.
  - Later decision, 2026-12-29: #4319 switched it on in `stg` and `prd` by the owner's decision, merged into `develop` right after this change, so there too only runners of 179 or newer take part once the release reaches them.
- **Deploy order: the runners first, then the hub.**
  A hub of this change before the runners places nothing until a runner of 179 runs on both devices of a placement, so it costs placements on `dev` meanwhile, never a refusal.
  A runner of this change at a hub of before takes a placed VM above one core, which that hub places only for a running `test.run`.
