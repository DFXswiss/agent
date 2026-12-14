# WORKVM-RELEASE-IN-USE – a task VM that another session still uses stays

Additive change (ADR-027 section 3).
`docs/platform/spec/13-work-vm.md` section 2.

- `ops/objects.json#/$defs/result_workvm_release`: the optional boolean `in_use`.
  The runner answers
  `{released: false, workvm_id, in_use: true}` when a session asks to release the task VM while another session holds
  it - a job of another live session of the task, a tool call in progress in the VM, or, while another live main
  session of the task exists, any start of the VM in flight, whichever session of the task triggered it (an implicit
  start and a call waiting for it until the call is counted, an explicit `workvm.request` of the VM's scope until it
  answered, a VM from the warm pool included, or the resume of the stopped VM until its caller has it), a job the
  runner did not start (one from before its restart) or a job list it cannot read; the VM stays.
- Fixture: `fixtures/ops/workvm.release.result/valid/in-use.json`.
- Guest: the guest validates operation answers against its bundled contracts (`contracts/mcp/objects.json` refers to
  `ops/objects.json#/$defs/result`).
  The change is recorded as `src/agent_guest/contract_changes/WORKVM-RELEASE-IN-USE.json`
  and gated by `guest_features.RELEASE_IN_USE`: a guest without it gets the refusal without `in_use`
  (`guest_features.without_in_use`, still `released: false`).

Rollout: hub first.
An older hub refuses a result with `in_use` (`additionalProperties: false`), so the runner follows
the hub; older guests need nothing (the runner leaves the field out for them).
