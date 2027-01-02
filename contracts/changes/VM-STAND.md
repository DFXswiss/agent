# VM-STAND – what keeps a stopped VM and a retired golden on a device

Additive change (ADR-027 section 3, ADR-093 addendum VM-STAND).
A stopped workgroup VM with suspended sessions read `sessions: 0` in every answer, because that count holds only the sessions that take a place on the VM.
Nothing named its golden in the platform overview, since when it was stopped, nor which golden images a device keeps and for which VMs.

- `common.json`: `$defs/vm_stand` `{golden_version, outdated, sessions, stopped_at, disk_used_bytes, holds}` and `$defs/golden_state`.
  `sessions` counts every bound session that has not ended, per state, also the suspended ones.
  `holds` gives per cause the number of holds and the oldest `since`; it names no session, because readers of a device may not read every workgroup on it.
- `api/platform-fleet.response.json`, `api/org-devices.response.json` and `vm_load` of `api/objects.json` (`GET /v1/workgroups/{wg}`): optional `stand` of an agent or pool VM.
  The count `sessions` beside it keeps its meaning.
- `api/platform-fleet.response.json`: optional `goldens` per device, null until it reported them, with the VMs that keep each (`kept_by` at most 20, `kept_by_total` all).
  `set_aside_total` counts those of them that were set aside after a failed restart: their disk is kept for the analysis, and no switch ends their stay.
  `outdated` is also true for a VM whose golden the device reported as retired, so it holds for a VM set aside too, also from a runner that does not report the hold `set_aside` (PR-5895).
- `outbox/goldens.json` (new item kind `goldens`): the whole set of golden images on the device with their measured size.
- `api/device-state.response.json`: optional `report_goldens`, the constant true.
- `ws/sse/platform_fleet.json`: the empty frame `platform_fleet` to the platform admins after the stored overview took such a report.
- Hub migrations `20270102161000_vm_stopped_at` and `20270102161500_device_goldens`, runner migration `20270102162000_golden_report`.
- Fixtures: `valid/vm-stand.json` of the three answers, `fixtures/outbox/goldens/`, `fixtures/ws/sse/platform_fleet/`, `fixtures/api/device-state.response/valid/report-goldens.json`.

Compatibility: a hub refuses a push that holds an item kind it does not know, so a runner sends `goldens` only while the device state carries `report_goldens`.
An older runner reads past that field and reports no goldens; the hub then serves `goldens: null`, and `stand` from what the runner reports already.
A client of an older hub finds neither field and shows the count it has.

Rollout: in any order.
