# FLEET-ASSIGNMENT – which VM on which device carries which CI check or test run, and why work waits

Additive changes (ADR-027 section 3).
Follow-up of FLEET and ADR-1836; 03-api.md section 4.11, 08-monitoring.md section 6.2.

## The device state

- `api/device-state.response.json`: `report_vm_assignment`, always true from this hub; absent from an older hub.
  A runner names `assignment` in a work VM sample only while it reads this field, so an older hub never gets a field it refuses.

## The metric sample

- `outbox/objects.json#/$defs/metric_sample`: the optional `assignment` of a `workvm` sample (`$defs/vm_assignment`): `role` (the scope the runner's own code set: `task`, `session`, `run`, `ci`, `browser`, `login`), `executing` (a job runs in it now), the optional `image` (its work image) and, for the VM of a CI check only, `ci` (`$defs/vm_assignment_check`: `check_id`, `check`, optional `sha`).
  No repository, pull request number, command or output comes from the device.
- The hub keeps the newest assignment per work VM and session in `hub.workvm_assignment` (migration `20261221090000_workvm_assignment`).

## The platform overview

- `api/platform-fleet.response.json`, every VM: `task_id` (a work, CI or test VM: the task of its session, an ID only; null for an agent or pool VM) and `assignment` (`$defs/vm_assignment`).
  The `assignment` holds `role`, `image` (the index of its name in `images`), `activity` (`starting`, `executing`, `idle`, `unknown`), `reported_at` (null when it is the time of the VM's newest sample) and `ci` with `check` and `check_id` while the report is fresh.
- `images`: the work images the listed VMs name, each once; `assignment_cap`: the hub's core cap of the ordinary work VMs and the roles it holds for, once for every VM (null while `work_vm_one_core` is off).
  What thousands of VMs share is sent once; the web resolves it back, so every VM still shows its image, report time and core limit.
- `ci_pulls`: per listed CI VM with a fresh check of an organization the reader is an active member of, its head commit and the open pull request with that head (`repo`, `number`).
  Each entry names its VM by `vm_id` and `session_id`, the key of the VM in `vms` (a random VM ID may repeat, as `hub.workvm_assignment` keys it); the web reads an entry without `session_id` (a hub before the follow-up of #1888) as not matched.
  They come only from the hub's own record (`hub.core_pull` of the organization of the VM's session, E-93), null while it keeps none, and never reach a platform admin outside that organization.
- Every device: `vm_queue`, its fresh VM start queue (per kind `session`, `work`, `ci`, the reasons `cpu`, `memory`, `disk`, `macos`, `turn`, `none`, the oldest `since`); null when not known.
- `hardware_total.pool_ready`: the ready warm pool VMs of the listed devices that are online and whose newest sample is not stale; an offline device or an old report adds nothing.
- `work_state`: over the listed devices and VMs, the starts `queued` at the hub, those `waiting_for_vm` on a device per kind, `queues_unknown`, and per kind of VM (`work`, `ci`, `test_run`) how many are `starting`, `executing`, `idle`, `unknown`; a test VM never counts as work.
- An older hub sends none of them; the web reads a missing one as not known, never as zero.
