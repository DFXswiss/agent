# FEATURE-DIFFERENCE – the platform overview names a runner device that announces other features than the rest

Additive change (ADR-027 section 3).
Rule [E-78](../../docs/platform/KONZEPT.md#e-78): runner devices are interchangeable, and none has a role, task or right another one does not have; `agent_hub.device.parity`, 03-api.md section 4.11.

- `common.json`: `$defs/device_feature_difference` (`{extra, missing}`, both sorted lists of feature tokens).
  The common features are those more than half of the compared devices announced on their last connection (header `Agent-Features`); `extra` are the ones only this device or a minority announced, `missing` the common ones it did not announce.
- `api/platform-fleet.response.json`: optional `feature_difference` per device.
  It is null for a device that does not differ and for one that is not compared; an older hub does not send it.
- Compared are the listed active devices of the kind `platform` that connected at least once.
  A device of an organization is not compared until D-538-1 (A25 point 3), and the central executor's host is no device of this list.
- The figure is a judgement of what the devices announced; no placement reads it.
- No new route, statement, error code or migration: the device read of the route takes one more column of `hub.device`.
- Fixtures: `fixtures/api/platform-fleet.response/{valid/figures.json,valid/basic.json,invalid/feature-difference-without-missing.json}`.

Rollout: the hub alone; no runner or guest change.
