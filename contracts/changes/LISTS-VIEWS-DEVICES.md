# LISTS-VIEWS-DEVICES – the hub orders the lists of devices, VMs and sessions and the audit of an organization

The third part of [LISTS-VIEWS](LISTS-VIEWS.md): the remaining list pages with a stored value get the order of the hub (KONZEPT E-101).

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed

- `api/monitoring-overview.request.json` (`GET /v1/monitoring/overview`): optional `sort` with `part=unassigned`, `part=device` and `part=vm`, by `vm.created_at` and `session.active_at`.
- `api/platform-fleet.request.json` (`GET /v1/platform/fleet`): `part=vms` takes `sort` with the new value `kind` and with `memory`, the latter with `dir`, `part=orgs` takes `sort` with the new values `newest` and `oldest`.
- `api/org-audit.request.json` (`GET /v1/orgs/{org}/audit`): optional `sort`, not together with `target`.
- No response gets a new field.

## Meaning

- `sort` is `newest` or `oldest` first, for the VMs of the platform `kind` or `memory`; any other value is `400 request_invalid` at `/sort`.
- Unassigned entries: the VMs stand before the sessions in both orders, and `oldest` turns each of the two round.
  The time of a VM is its creation and that of a session its last activity, so one order over both would compare what cannot be compared.
- Sessions stand by their last activity: `oldest` begins with the session that has rested longest.
- VMs of the platform: `kind` is the order without `sort`, named so that a client learns from the first page whether the hub orders them; it takes no `dir`.
- VMs of the platform: `memory` is the share of its memory a VM has in use, as its row names it (`memory_share`).
  A VM without the figure comes before every other, and VMs of one share stand by kind and ID in both directions.
- Organizations of a device: their IDs begin with the time of their creation, so the order by ID is `oldest`, the order without `sort`.
- Audit of an organization: `oldest` begins with the first row the reader may read and that the filters keep.
  A row written while the list is read stands at its end.
- A cursor belongs to its order, its filters and its search; with another one it is `400 request_invalid` at `/before`.
  The cursor of a list's own order is the one of before and names none of them; only the audit with `sort=newest` binds its cursor to the filters, as the account audit does.
- `total` is the one of the list: an order changes no number.
  The audit of a task names it oldest first only when its first page reached the end.

## Who sees which field

- Unassigned entries, VMs of a device and sessions of a VM: the member reads the rows of the readable workgroups alone; the conditions stand in front of the order and the cursor.
- Fleet: an administrator of the platform, who sees `memory_share` of every VM and every organization of a device.
- Audit: the walk applies the reader's rights to every entry, forwards and backwards alike, and a page that finds no row says nothing of the ones it left out.

## Not offered

- The work VMs of a session: the hub stores the time of the newest sample, which changes with every sample, and no time of creation; so `part=session` keeps the one order by ID and refuses `sort`.
- The audit of a target: its window holds the newest 250 entries of the actions asked for, so an order that begins with the oldest would begin in the middle.
- The starts that wait on a device (`part=queue`): the longest waiting first is the order the device starts them in.

## Compatibility

- An older client works with a newer hub: it never sends `sort` for these lists.
- An older hub refuses it with `400 request_invalid`; the web client then reads the list as before and shows no order (LISTS-VIEWS, section "Compatibility").
- The stored answer of the fleet keeps its form: an index a hub of before stored lacks the ranks of the VMs (`vm_memory`), and the reader makes them of the rows until the next build.

## Hub

- `agent_hub.events.views` gives the names of the orders and the marks of the cursors.
- `agent_hub.monitoring.read` reads each page in either direction; `agent_hub.platform.fleet_pages` ranks the VMs at the build.
- `agent_hub.audit.walk` walks upwards by the same index ranges as downwards, with the same bound of what one request reads.
- No migration: every index of these lists holds the whole order and is read forwards or backwards.
- Tests: `tests/platform/hub/monitoring/test_overview_unassigned.py`, `tests/platform/hub/monitoring/test_fleet_samples.py`, `tests/platform/hub/audit_api/test_walk.py`, `tests/platform/hub/audit_api/test_list.py`.

## Fixtures

- `monitoring-overview.request`: `valid/oldest-of-a-device.json`, `invalid/sort-name.json`.
- `platform-fleet.request`: `valid/vms-by-memory.json`, `valid/orgs-newest.json`.
- `org-audit.request`: `valid/oldest.json`, `invalid/sort-action.json`, `invalid/sort-with-target.json`.
