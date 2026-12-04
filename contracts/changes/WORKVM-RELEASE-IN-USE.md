# WORKVM-RELEASE-IN-USE – a task VM that another session still uses stays

Additive change (ADR-027 section 3). `docs/platform/spec/13-work-vm.md` section 2.

- `ops/objects.json#/$defs/result_workvm_release`: the optional boolean `in_use`. The runner answers
  `{released: false, workvm_id, in_use: true}` when a session asks to release the task VM while another live session of
  the task has a job running in it; the VM stays.
- Fixture: `fixtures/ops/workvm.release.result/valid/in-use.json`.

Rollout: hub first. An older hub refuses a result with `in_use` (`additionalProperties: false`), so the runner follows
the hub.
