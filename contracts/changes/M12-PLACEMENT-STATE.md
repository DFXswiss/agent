# M12-PLACEMENT-STATE – contract changes

Rule E-58 of KONZEPT (owner's decision of 2026-12-04): a business figure, state or rule is computed once, by the hub,
and served; clients show it. Designs: ADR-075 addendum E-58, ADR-093 addendum E-58, ADR-056 section 4a.

- `api/objects.json`: `effective_placement` (the workgroup default as new tasks get it, `placement` or `null`) and
  `default_stale` (boolean); `vm_upgrade_view` (the device's `vm_upgrade` with the hub's `status` `switching`/`moves`/
  `held` and `without_state` `[{session_id, checkpoint_at|null}]`, both required); `vm_load.upgrade` is a
  `vm_upgrade_view` (or `null`). The outbox `vm_upgrade` the device reports is unchanged.
- `api/workgroup-get.response.json`: `placement`, `effective_placement` and `default_stale` required.
- `api/workgroup-placement-get.response.json`, `api/workgroup-placement-put.response.json`: `effective_placement` and
  `default_stale` required.
- `api/workgroup-vm-switch.response.json`: `upgrade` is a `vm_upgrade_view` (or `null`).
- `api/me-agents-list.response.json`: every row carries `main` (required): the user's main orchestrator.
- `api/tasks-create.request.json`: `placement` is the object as before or the text `"automatic"`.
- Fixtures: `workgroup-get.response/valid/derived.json` (shared: the hub tests produce it, the web client renders it,
  the agent tool prints it) and `me-agents-list.response/valid/main.json` (the same); the old forms are refused by
  `workgroup-get.response/invalid/placement-without-effective.json`, `…/invalid/upgrade-without-status.json`,
  `…/invalid/upgrade-status-unknown.json`, `workgroup-placement-get.response/invalid/placement-without-effective.json`,
  `workgroup-placement-put.response/invalid/placement-without-effective.json`,
  `workgroup-vm-switch.response/invalid/upgrade-without-status.json`, `me-agents-list.response/invalid/missing-main.json`
  and `tasks-create.request/invalid/placement-other-text.json`; `tasks-create.request/valid/placement-automatic.json`.
