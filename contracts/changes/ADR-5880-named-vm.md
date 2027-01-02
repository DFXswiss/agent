# ADR-5880 – contract change (the hub names the VM of every session)

Additive contract change (ADR-027 section 3) of step 3 of ADR-5880, rule E-113: a device chooses no VM, the order names it.
One new audit action, no new route, no new error code.
Hub migrations `20270102163000_session_named_vm` and `20270102163001_session_named_vm_indexes`.

- `GET /v1/device/state`, `sessions[].vm`: the VM the device runs the session in, `{id, create}`, for a start, a start set up again, a resume, a subagent and a terminal.
  `create` is null for a VM that exists, else the size (`cpus`, `memory_mib`, `disk_gib`) and the `image` of a new one.
  The hub makes the ID of a new VM, so several sessions can wait for one VM and a repeated order never makes a second one.
  Null: the hub has no decision, and the device refuses the order with `decision_missing sessions.vm`.
  So it is for a moment when the named VM is deleted, or known as another device's or another workgroup's: the hub names the next one right after the report and sends the hint `reconcile`.
- `image` has one value, `session`: the newest session golden the device holds.
- `POST /v1/device/operations`, the answer of an accepted `subagent.request`: `child_vm` in the same form, only to a device that announced the feature `vm.named`.
  The parser of an older runner refuses unknown fields of this answer.
- `vm_id_pref`, `vm_dedicated`, `vm_cpus` and `session_vm_order` stay for a runner that still chooses the VM itself.
  Such a runner reports its choice after the fact, with `vm_id` of `vm_ready` and the later steps; the hub accepts it and its name follows.
- From a device that announced `vm.named`, `vm_id` of a `session_transition` only confirms the ordered VM.
  Another VM there is a defect of the runner: the order stays, and the hub writes `session.vm_not_ordered {ordered_vm_id, reported_vm_id}` (group `session`, by the device) once per session and VM, also when its reports alternate.
  A VM that is deleted or replaced by then is none.
  While the session has no VM, the one a platform operator chose for its task is the ordered VM; a choice stored by anyone else is no order.
- Fixtures: `api/device-state.response/valid/vm-preference.json` (both forms), `api/device-operations.response/valid/subagent-vm.json`, `invalid/child-vm-without-create.json`.
