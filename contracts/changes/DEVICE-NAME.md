# DEVICE-NAME – a device without a label is named after its hardware

Additive changes; an older hub never sends the new field, an older client ignores it.

- `common.json`: `device_name_hint` (1–100 code points, the label limit of `body_device_profile`).
- `api/org-devices.response.json`, `api/monitoring-overview.response.json` (`devices[]`) and `api/objects.json`
  `device_ref` (`GET /v1/workgroups/{wg}` `devices[]`): optional `name_hint`, the hardware name the device's runner
  proposed with the header `Agent-Device-Name` of `GET /v1/device/ws` (a Mac: model and chip; Linux: maker and model;
  else the host name).
  Absent while none is known.
