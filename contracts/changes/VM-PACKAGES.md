# VM-PACKAGES – contract changes

ADR-027 section 3.
Rule E-83 and `docs/platform/adr/1085-vm-sizes-are-cpu-packages.md`: a Lima VM is sold only in packages of 1 CPU core, 2 GiB RAM and 15 GiB disk, 1 to 12 packages per VM.
The number of cores is the only size input; the size names `standard`, `large` and `xlarge` are no input any more.
Not additive for the inputs that named a size; additive everywhere else, and every stored record that names a size stays readable.

- `vm/packages.json` (new data file, ADR-1085 D14): the one catalogue of the 12 packages, each with `cpus`, `memory_mib` (2048 per core) and `disk_gib` (15 per core), and the fixed sentence of `vm_size_invalid`.
- `vm/packages.json` per device class (owner decision of 2026-12-14): `classes.M6` (2 GiB RAM and 15 GiB disk per core, sold) and `classes.M5` (6 GiB RAM and 25 GiB disk per core, never sold); the bounds, `error_code` and `message` stay at the top.
- `common.json`: `vm_class` (`M6`, `M5`); `api/device-state.response.json` names it for the device and next to `vm_cpus` for every session; `api/platform-fleet.response.json` names it per device.
- `api/platform-device-vm-class.request.json` and `.response.json`: `PUT /v1/platform/devices/{device}/vm-class` of a platform operator, audited as `device.vm_class` (`audit/device.vm_class.json`).
- `api/public-vm-offers.request.json` and `.response.json`: `GET /v1/public/vm-offers` without sign-in, the twelve offers of class M6 only, the Mac and the estimate of the calculator.
- `common.json`: `vm_cpus` (integer 1 to 12), the size of every VM.
- `common.json`, `enums/error-codes.json`: `vm_size_invalid` (400) and the `detail.reason` values `cores_missing`, `cores_out_of_range` and `size_name`.
- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `vm_size_invalid`.
- `ops/objects.json`: `params_workvm_request` and `params_test_run` take `cpus` instead of `size`; `workvm_size` is history only (stored params, results and events of older records).
- `ops/objects.json`: `result_workvm_request` and `workvm_resources` name `cpus`; `size` stays readable for older results; `workvm_resources.reason` gains `requested`.
- `mcp/objects.json`: `workvm_exec` and `workvm_browse` take an optional `cpus` for a call that must obtain a VM; `workvm_status` no longer requires `size`.
- `events/objects.json`: `workvm.run` no longer requires `size`; `test.run` names `cpus`, an older event `size`.
- `outbox/objects.json`: a `runtime` item names its capacity instead of a size (`size` optional, at least one of both; the hub refuses an item with neither); `ci.job` gains `cpus`.
- `audit/ci.job.json`: `cpus`; `audit/wg.placement.json`: `session_vm_cpus`.
- `api/device-state.response.json`: every session names `vm_cpus`, the size of its workgroup's session VM; `billing.api` 3: the hub takes a `runtime` item without a size.
- `api/orgs-create.request.json` (required) and `api/org-log-append.request.json` (with a `wg_create`): `session_vm_cpus`.
- `api/workgroup-get.response.json`, `api/workgroup-placement-get.response.json`, `api/workgroup-placement-put.response.json`: `session_vm_cpus`; `api/workgroup-placement-put.request.json`: optional `session_vm_cpus` (an admin of the organization).
- `api/objects.json`: `price_list_body.runtime` takes the package form `{per_package_hour, mac_packages}` next to the size form; `customer_prices` gains `per_package_hour`, `mac_usd_per_hour` and `mac_packages` (a list of the package form, whose `hourly` is empty).
