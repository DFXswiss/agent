# ADR-1872 – contract change (the soft target of open sessions per session VM)

Additive contract change (ADR-027 section 3): the hub names its soft target of open sessions per running session VM of a package.
No new route, no new audit action, no new error code, no migration, no new device feature.

- `GET /v1/device/state`: optional top-level `session_vm_open_targets`, a list of `{cpus, memory_mib, open}`.
  The hub sends the packages of the device's class that have a target: today one entry, 4 cores, 8192 MiB, 12 open (`agent_hub.placement.density`); an empty list for a device without a class.
  It is a constant of the hub: the route runs no statement more for it (ADR-1191).
- The runner orders its running VMs of exactly that package by the target and holds back one its measurements show crowded, as the last resort (`agent_runner.vm.density`).
  It is no limit: every room check of `agent_runner.vm.room` stays and decides first; no session is refused and no VM started for the count alone.
- An older runner reads past the unknown top-level field, as it did with `default_cpus` and `test_rule`, and keeps the order by VM ID; a runner without the field from an older hub does the same.
- The runner metric `agent_runner_vm_room_checks_total` gains the result `crowded`, and the line `runner.vm.placement` the optional fields `density`, `open` and `target`.
- Fixtures: `api/device-state.response/valid/session-vm-open-targets.json`, `invalid/session-vm-open-targets-zero.json`.
