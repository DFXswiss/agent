# HOT-38 – contract changes

ADR-027 section 3. Additive only (ADR-111).

- `api/workgroup-placement-put.request.json`: optional `vm_per_task` (the workgroup is a test workgroup: every task
  runs in a fresh VM of its own; absent: unchanged).
- `api/workgroup-placement-get.response.json`, `api/workgroup-placement-put.response.json`: optional `vm_per_task`
  (always sent by this hub).
- `audit/wg.placement.json`: optional `vm_per_task` (the value after the change).
- `api/device-state.response.json`: optional `vm_dedicated` per session (the session's workgroup is a test workgroup;
  absent means false).

Compatibility: an older web client or CLI leaves the setting as it is (the field is optional in the request); an older
runner ignores `vm_dedicated` and places the session as before; an older hub never sends it.
