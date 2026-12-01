# FLEET – the platform overview of every device and VM for platform admins

Additive changes (ADR-027 section 3). 03-api.md section 4.11, 08-monitoring.md section 6.2, 06-web.md section 7.6.

- `api/platform-fleet.{request,response}.json`, row `GET /v1/platform/fleet` in `api/INDEX.json` (auth `browser`, new
  right `platform:admin`: the platform role `operator` or `inviter` of the platform log; read resource
  `platform.fleet`): every device that is not removed (platform and org devices of every org) with presence, version,
  capacity and the newest device sample, every workgroup, pool and work VM of these devices with kind, state,
  `broken`, size, org, workgroup, occupying sessions or the session of a work VM and the newest sample, and the orgs
  they name with `private` and the founder of a private org. Operational data only: no name, no task, no text.
- `audit/read.platform.fleet.json`, `enums/audit-actions.json`: the read action `read.platform.fleet`.
- `outbox/objects.json#/$defs/metric_sample`: optional `cpus` (1–1024) on `vm` and `workvm` samples, the configured
  vCPUs; a `vm` sample of a VM set aside after a failed restart (`runner.vm_broken`) carries the state `broken`. An
  older hub refuses a `metrics` item with `cpus` (`request_invalid`), so the hub is rolled out before the runner.
- `enums/ui-views.json`: the view type `platform-fleet` (`/platform/fleet`); an older hub counts it as `other`.

The runner also reports stopped work VMs (with their sizes) and the VM memory as physical footprint (`phys_footprint`
of the VZ process and its hostagent) instead of their resident set size; neither changes a contract.
