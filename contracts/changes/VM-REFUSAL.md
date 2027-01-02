# The refused start of a VM – contract changes

ADR-5880 sections 2, 4 and 5 (step 5), ADR-2928 decision 9 (additive: every message that was valid stays valid).
The hub judges a device for a new session VM by the figures the device refuses it by.
A refusal reaches the hub with its figures, is stored, and is not repeated while the device reports the same figures.

## The one calculation

- RAM: the VM needs its memory plus the host share of one VM (208 MiB), and so does every VM the hub promised since the
  device's last measurement.
- Disk: the free space of the container less its reserve less what the VMs being started are charged, at most 16 GiB
  each.
- `tests/platform/hub/scheduler/test_one_calculation.py` compares both sides over a grid of figures and fails when they
  drift apart.

## Device API

Producer: the hub; consumer: the runner.

- `api/device-state.response.json`, top level: optional `refusal_reports: true` - this hub reads `refusal` of a failed
  `session_transition` and the capacity counter `disk_container_starting_mib` (both below).
  A hub of this change always sends it; an older runner ignores it.
  Fixture: `valid/refusal-reports.json`.

Producer: the runner; consumer: the hub.

- `common.json`, capacity of a heartbeat: optional `disk_container_starting_mib` - what the VMs being started on the
  device are charged in the container; the free space does not show them yet.
  A measured figure, no judgement.
  An older hub closes a connection that sends an unknown counter, so the runner sends it only when the device state
  names `refusal_reports`.

## Outbox

Producer: the runner; consumer: the hub.

- `outbox/objects.json#/$defs/body_session_transition`, variant `failed` with the reason `capacity_exhausted`: optional
  `refusal {resource, need_mib, free_mib}` - the device could not hold the VM of this start.
  `resource` is `memory` or `disk`; `need_mib` what the VM needs; `free_mib` what the device measured free for it.
  The transition names the session whose start was refused; the refusal says nothing else about a session.
  A start refused for anything else carries none: no turn, no golden yet, an incomplete order, or an order that fails the
  checks against a dishonest hub (ADR-820 sections 3 and 4).
  An older hub refuses the field, so the runner sends it only when the device state names `refusal_reports`.
  Fixtures: `valid/failed-refusal.json`, `invalid/refusal-not-failed.json`, `invalid/refusal-unknown-resource.json`.

## User API

Producer: the hub; consumers: the web and the agent tool.

- `api/org-devices.response.json`, row of a device: optional `vm_refusal {resource, need_mib, free_mib, refused_at,
  changed_at}` - the newest refusal of the device.
  `changed_at` is null while the device reports the figures it refused with: until then it gets no VM of that size or a
  larger one.
  Fixtures: `valid/vm-refusal.json`, `invalid/vm-refusal-with-session.json`.
- `ws/sse/device_refusal.json`: the new frame `device_refusal` of `GET /v1/stream`, `{device_id, vm_refusal}`, when a
  refusal is stored and when it ends ([KONZEPT E-105](../../docs/platform/KONZEPT.md#e-105)), to the organizations that
  list the device.
  A client that does not know it drops it.
  Fixtures: `ws/sse/frame/valid/device-refusal.json`, `ws/sse/frame/invalid/device-refusal-without-device.json`.

## Roll-out

Hub first, then the runners.

- New hub, older runner: no refusal figures and no starting counter.
  The device takes nothing until its next heartbeat after a refusal, as before.
- New runner, older hub: the device state names no `refusal_reports`, so the runner sends neither.

No guest contract changes: the guest version stays.
