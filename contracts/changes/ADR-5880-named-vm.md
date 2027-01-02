# ADR-5880 – contract change (the hub names the VM of every session)

Additive contract change (ADR-027 section 3) of step 3 of ADR-5880, rule E-110: a device chooses no VM, the order names it.
No new route, no new audit action, no new error code.
Hub migrations `20270102163000_session_named_vm` and `20270102163001_session_named_vm_indexes`.

- `GET /v1/device/state`, `sessions[].vm`: the VM the device runs the session in, `{id, create}`, for a start, a start set up again, a resume, a subagent and a terminal.
  `create` is null for a VM that exists, else the size (`cpus`, `memory_mib`, `disk_gib`) and the `image` of a new one.
  The hub makes the ID of a new VM, so several sessions can wait for one VM and a repeated order never makes a second one.
  Null: the hub has no decision, and the device refuses the order with `decision_missing sessions.vm`.
- `image` has one value, `session`: the newest session golden the device holds.
- `POST /v1/device/operations`, the answer of an accepted `subagent.request`: `child_vm` in the same form, only to a device that announced the feature `vm.named`.
  The parser of an older runner refuses unknown fields of this answer.
- `vm_id_pref`, `vm_dedicated`, `vm_cpus` and `session_vm_order` stay for a runner that still chooses the VM itself.
  When such a runner takes another VM than the named one, the hub's name follows its report.
- Fixtures: `api/device-state.response/valid/vm-preference.json` (both forms), `api/device-operations.response/valid/subagent-vm.json`, `invalid/child-vm-without-create.json`.
