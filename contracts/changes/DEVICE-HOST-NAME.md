# DEVICE-HOST-NAME – a platform device is named by its host name (ADR-3033)

Additive changes; an older hub never sends the new field, an older client ignores it.

- `common.json`: `device_host_name` (one label of 1–100 code points without white space, a dot or a control character).
- `api/org-devices.response.json` and `api/platform-fleet.response.json` (`devices[]`): optional `host_name`, the first label of the host name a platform device's runner names with the header `Agent-Host-Name` of `GET /v1/device/ws`.
  Absent while none is known, and always for an organization's own device: this field adds no host name for it, though the `name_hint` of such a computer without a model may still be its host name, as before.
- `localhost` is excluded by the runner and the hub, not by the pattern of `device_host_name`.
