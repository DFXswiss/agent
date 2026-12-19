# FLEET – the platform overview of every device and VM for platform admins

Additive changes (ADR-027 section 3). 03-api.md section 4.11, 08-monitoring.md section 6.2, 06-web.md section 7.6.

- `api/platform-fleet.{request,response}.json`, row `GET /v1/platform/fleet` in `api/INDEX.json` (auth `browser`, new
  right `platform:admin`: the platform role `operator` or `inviter` of the platform log; read resource
  `platform.fleet`): every device that is not removed (platform and org devices of every org) with presence, version,
  capacity and the newest device sample, every workgroup, pool and work VM of these devices with kind, state,
  `broken`, size, org, workgroup, occupying sessions or the session of a work VM and the newest sample, and the orgs
  they name with `private` and the founder of a private org.
  Operational data only: no name, no task, no text.
  Every
  list is bounded: `devices_truncated`, `vms_truncated`, `orgs_truncated` and per device `org_ids_truncated` (each
  `true` only when the hub cut it).
- `api/platform-fleet.response.json`: the optional `hardware_total` (`devices`, `cpus`, `cpus_devices`,
  `memory_total_mib`, `memory_devices`), the hub's sums of the logical CPUs and the installed RAM of the listed devices,
  each over the devices that reported it; a sum is null while none did.
  An older hub sends none, and the web then shows no total row.
- `audit/read.platform.fleet.json`, `enums/audit-actions.json`: the read action `read.platform.fleet`.
- `outbox/objects.json#/$defs/metric_sample`: optional `cpus` (1–1024) on `vm` and `workvm` samples, the configured
  vCPUs; a `vm` sample of a VM set aside after a failed restart (`runner.vm_broken`) carries the state `broken`.
- `outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` (08-monitoring.md section
  1.1): the optional memory inside a `vm` or `workvm`: `guest_mem_total_bytes`, `guest_mem_available_bytes`,
  `mem_reserve_bytes`, `swap_total_bytes`, `mem_psi_{some,full}_avg{10,60}` (new `$defs/psi_percent`, 0–100),
  `oom_kills`, the light `mem_state` (`ok`, `tight`, `full`) and `mem_alarms` (`reserve`, `pressure`, `oom`).
  Total,
  available, reserve, light and alarms come together; the other parts only with them.
  In the API (overview,
  `metrics` frames, platform overview) the fields appear only on a sample that has them.
  Hub migration
  `0072_sample_vm_values` stores them.
- `guest/objects.json` (`GET /v1/metrics`, 03-api.md section 7.1), the first guest with the change
  `FLEET` (`src/agent_guest/contract_changes/FLEET.json`; 0.33.0 when it was recorded): optional `vm.mem_free_bytes`, `vm.swap_total_bytes`, `vm.mem_psi_{some,full}_avg{10,60}` and `vm.oom_kills`, each only when the guest's kernel has
  its source.
  An older runner ignores them.
  A newer runner reads an older guest's answer without them: it still judges
  the light from `mem_total_bytes` and `mem_used_bytes` (MemTotal and MemTotal − MemAvailable), so only the `reserve`
  alarm is possible and pressure, OOM kills and swap stay unknown until the VM's image has the new guest.
- `enums/ui-views.json`: the view type `platform-fleet` (`/platform/fleet`); an older hub counts it as `other`.
- `api/platform-fleet.response.json`: the kind `ci`, reserved until then, names a work VM the hub knows as a CI VM
  (`hub.ci_vm`, or a `runtime` item of `vm_kind` `ci` in `hub.reservation_counter`); such a VM is no longer listed
  or counted as `work`.
  The optional `summary.groups` counts the VMs of the whole platform per group before any cap.
  An older hub lists a CI VM as `work` and sends no `groups`; the web and the agent tool already know the kind and
  the group `ci` and read no `groups`, so no client must change first.

Rollout: hub first (migration `0072_sample_vm_values`, then the code).
An older hub refuses a whole `metrics` item with `cpus` or a
memory field (`request_invalid`), so the runner follows the hub; the guest can come with or after the runner.

The runner also reports stopped work VMs (with their sizes) and the VM memory as physical footprint (`phys_footprint`
of the VZ process and its hostagent) instead of their resident set size; neither changes a contract.
