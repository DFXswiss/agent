# FLEET-DEVICE-CONNECTIONS – the platform overview names the prepared connections of the device calls

Additive change (ADR-027 section 3).
03-api.md section 4.11.

- `api/platform-fleet.response.json`: the optional `device_connections` of the answer, null until the hub process opened
  a connection for the device calls (`agent_hub.device.rehearsal`): `prepared` the connections on which the statements
  of `GET /v1/device/state` were planned before they were lent, `failed` those lent without it because that failed,
  `skipped` those lent without it because no active device had connected yet, `last_at` and `last_ms` the time and the
  duration in milliseconds of the newest preparation, both null without one.
- The figures count since the start of the process, with the connections opened later in place of expired ones.
- The hub reads them from the memory of its process when it makes the answer: no statement and no file, so the answer's
  time does not change (ADR-1191).
- An older hub sends no `device_connections`; the web client and the agent tool do not show it, so nothing else changes.
- Operational data only, for the platform admins who read the overview already: counts, one time and one duration, no
  device, no name and no value of a user.
