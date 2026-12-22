# VM-PACKAGES – contract changes

ADR-027 section 3.
Rule E-84 and `docs/platform/adr/1085-vm-sizes-are-cpu-packages.md`: a Lima VM has N CPU cores, N a size of the table of its device's class; RAM and disk follow from that row.
The number of cores is the only size input; the size names `standard`, `large` and `xlarge` are no input any more.
Not additive for the inputs that named a size; additive everywhere else, and every stored record that names a size stays readable.

- `vm/packages.json` (new data file, ADR-1085 D14, D15, D16): the one catalogue, one entry per device class.
  Each entry has `sold`, `overcommit`, `chips`, `sizes` (rows of `cpus`, `memory_mib` - a number or `device_budget` - and `disk_gib`) and `legacy_names`.
  Class M6 is sold and never handed out twice: 1/2048/15, 2/4096/30, 4/8192/60, 8/16384/120, 12/`device_budget`/180.
  Class M5, the operator's own devices, is never sold and handed out several times over: 1/2048/15, 2/4096/30, 4/8192/60, 8/16384/120, 16/49152/240.
  Its disks follow 15 GiB per core as on class M6 since the owner decision of 2026-12-19 (ADR-1085 addendum of that day); before, 25, 25, 50, 100 and 200 GiB.
  `error_code` and `message` are the code and the fixed sentence of `vm_size_invalid`.
- `common.json`: `vm_cpus` (the sizes of every class: 1, 2, 4, 8, 12, 16), `vm_cpus_sold` (the sizes of the class sold: 1, 2, 4, 8, 12, the public offers), `vm_class` (a class name checked by its form only, `^[A-Z][A-Z0-9]{0,15}$`; which classes exist the catalogue says, today M6 and M5).
- `api/device-state.response.json`: `vm_class` for the device and next to `vm_cpus` for every session, null for a device of a chip no class names; `api/platform-fleet.response.json` names it per device, null likewise.
- `api/platform-device-vm-class.request.json` and `.response.json`: `PUT /v1/platform/devices/{device}/vm-class` of a platform operator, the operator's choice that wins over the class of the device's chip, audited as `device.vm_class` (`audit/device.vm_class.json`, `previous` null for a device without a class).
- `api/public-vm-offers.request.json` and `.response.json`: `GET /v1/public/vm-offers` without sign-in, the five offers of class M6 only (`vm_cpus_sold`), the Mac and the estimate of the calculator; `memory_gib` is 2 GiB per core, 24 for 12 cores, until the 12-core VM gets the device's VM budget.
  `enums/ui-views.json`: the public page `/offers` that shows them (06-web.md section 2.4b) is reported as the view type `other` (additive).
  `mac_booking` (boolean, required; additive for the clients, which ignore unknown fields) is whether the hub switch `mac_booking` is on (rule E-86, ADR-1106): only then the public page says that the workgroup books a Mac for at least `mac_minimum_hours`.
- `common.json`, `enums/error-codes.json`: `vm_size_invalid` (400) and the `detail.reason` values `cores_missing`, `cores_not_offered` and `size_name` (`cores_out_of_range` of an older hub).
- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `vm_size_invalid`.
- `ops/objects.json`: `params_workvm_request` and `params_test_run` take `cpus` instead of `size`; `workvm_size` is history only (stored params, results and events of older records).
- `ops/objects.json`: `result_workvm_request` and `workvm_resources` name `cpus`; `size` stays readable for older results; `workvm_resources.reason` gains `requested`.
- `mcp/objects.json`: `workvm_exec` and `workvm_browse` take an optional `cpus` for a call that must obtain a VM; `workvm_status` no longer requires `size`.
- `events/objects.json`: `workvm.run` no longer requires `size`; `test.run` names `cpus`, an older event `size`.
- `outbox/objects.json`: a `runtime` item names its capacity instead of a size (`size` optional, at least one of both; the hub refuses an item with neither); `ci.job` gains `cpus` (`common.json#/$defs/vm_cpus`: a size of a class).
- `audit/ci.job.json`: `cpus` (`common.json#/$defs/vm_cpus`: a size of a class); `audit/wg.placement.json`: `session_vm_cpus` (1 to 16).
- `api/config.response.json`: `features.vm_classes`, the hub's switch of the placement by device class (ADR-1085 D15); absent from an older hub, which a client reads as off.
- `api/device-state.response.json`: every session names `vm_cpus`, the size of its workgroup's session VM; `billing.api` 3: the hub takes a `runtime` item without a size.
- `api/orgs-create.request.json` (required) and `api/org-log-append.request.json` (with a `wg_create`): `session_vm_cpus`.
- `api/workgroup-get.response.json`, `api/workgroup-placement-get.response.json`, `api/workgroup-placement-put.response.json`: `session_vm_cpus`; `api/workgroup-placement-put.request.json`: optional `session_vm_cpus` (an admin of the organization; the hub takes a size of the class sold, or of the class of a device the organization owns).
- `api/objects.json`: `price_list_body.runtime` takes the package form `{per_package_hour, mac_packages, mac_minimum_hours?}` next to the size form, `per_package_hour` a number (the price of M6) or keyed by class sold (`{"M6": ...}`); `customer_prices` gains `per_package_hour`, `mac_usd_per_hour` and `mac_packages` (a list of the package form, whose `hourly` is empty).
