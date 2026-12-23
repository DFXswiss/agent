# FREE-FIGURE – contract changes

The owner's change of E-71 of 2026-12-22 (ADR-2020 D-2020-15, package ML-21), in the owner's words: „die agent api muss
doch wissen wie stark die runner frei sind, dafür braucht es doch diese zahl“.
The hub computes, stores and serves one figure of how free every device is, the disk included.

## Capacity of a heartbeat (additive)

`common.json#/$defs/capacity` gets one optional counter in MiB:

- `disk_container_size_mib`: the size of the APFS container of the VM storage (statfs of the volume of the session VMs'
  Lima home, the same read that measures `disk_container_free_mib`), rounded down; reported with
  `disk_container_free_mib`.
  The device measures it and judges nothing with it (E-76).

## The hub's figure

With every heartbeat that carries a load measurement, in the transaction of the score
(`agent_hub.stream.presence.record_load`, `agent_hub.scheduler.core.free_share`):

- CPU share `1 - cpu_use_pct / 100`, memory share `1 - memory_use_pct / 100`;
- disk share: the room a new session VM may still be promised in the container - `disk_container_free_mib` less
  `disk_container_growth_mib` less the hub's reservations on the device (`agent_hub.scheduler.diskroom.reservations`,
  `session_room_mib`) - divided by `disk_container_size_mib`;
- each clamped to 0..1, kept in thousandths and rounded down; the figure is the smallest of the three, and the binding
  resource the one it comes from (the first of `cpu`, `memory`, `disk` among equal shares).

A heartbeat without the size, without the disk figures or with incomplete ones (a free space without its growth) gives
no disk share and no figure (null); the hub never falls back to another figure or a default.

## Device rows of the API (additive)

`common.json#/$defs/device_load` (the `load` of every device row of `GET /v1/workgroups/{wg}`, `…/device-candidates`,
`GET /v1/orgs/{org}/devices`, `GET /v1/monitoring/overview` and `GET /v1/platform/fleet`) gets three required fields:

- `free`: the figure, 0 (at the limit) to 1 (wholly free), three decimals, or null;
- `free_binding`: `cpu`, `memory` or `disk`, null exactly when `free` is;
- `free_shares`: `{cpu, memory, disk}`, each 0 to 1 or null (the disk share without the figures; all three for a
  measurement from before this change).

The request reads the stored columns only (`agent_hub.scheduler.load.LOAD_COLUMNS`), never computes the figure.

## Roll-out

The hub first: an older hub refuses a heartbeat that carries the new counter and closes the socket.
Hub migration `20261222145000_device_free_figure` (nullable columns on `hub.device_load` and `hub.device`, the checks
of the history added NOT VALID).
The runner reports the size from its next release; until then the hub serves null for the figure, and no minimum runner
version rises.
