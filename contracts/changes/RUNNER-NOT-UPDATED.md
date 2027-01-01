# RUNNER-NOT-UPDATED: a resting session survives a release

A hub release that expects a newer runner, or a runner rollout, leaves the devices below the minimum runner version for a while although nothing failed.
Before this change the hub ended every resting session (`idle`, `suspended`) with a new instruction on such a device `stopped` with `device_failed` within seconds and rebuilt it elsewhere (the incident of 2026-12-21).
Now such a session stays on its device for `agent_hub.failover.outdated.GRACE` (two hours, counted from the first connection the hub judged below, `device.runner_below_since`, kept across reconnects), and its runner takes the withheld instruction in place once it reports the minimum.
Only after the grace does the hub move it, with a reason of its own.

## Enums

- `enums/session-failure-reasons.json` (and `common.json#/$defs/session_failure_reason`): `runner_not_updated` - the hub ended a resting session on an online device whose runner stayed below the minimum runner version for longer than the grace; the reason of that `stopped` session and of the first transition `requested` of its successor.
  The device did not fail: `device_failed` stays for a device that is gone.
  The guest never writes it.

## Session row

- `api/objects.json#/$defs/session_row`: the optional boolean `runner_not_updated`.
  With `failover_of`, it names a session the hub ended `runner_not_updated`; this session continues it on an updated device, not after a device failure.
  Absent from older hubs.
  The web client and the agent tool show their own line for it instead of the device failure line.

## Device state

- Nothing changes in `api/device-state.response.json`: the successor of a session ended `runner_not_updated` is not listed in `failovers` when the session it continues rested and nothing it accepted is handed over.
  It is listed when it repeats the last instruction of a session that rested for open work (ADR-4685).
  The successor's `context` is the checkpoint pinned at the move, and the hub moves the session only once the checkpoint of its last turn is complete (at most `agent_hub.failover.outdated.CHECKPOINT_WAIT` after it began to rest), so that pin is the checkpoint of its last turn.

## Data

- Hub migration `20261221172355_device_runner_below_since`: `hub.device.runner_below_since`, the first connection the hub judged the device's runner below the minimum; cleared once it meets it.
  Additive: an older hub never reads it.
