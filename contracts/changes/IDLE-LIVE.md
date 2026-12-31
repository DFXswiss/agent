# IDLE-LIVE – the runner takes the idle times of sessions without a restart

The decision is [ADR-4588](../../docs/platform/adr/4588-resting-sessions-give-way-and-a-start-waits-for-room.md), its amendment of 2026-12-31.

While sessions wait for room, the hub names a device `idle.session_s` and `idle.vm_s` of at most 300 seconds in `decisions` of the device state.
A runner restarted itself for every changed leaf of `decisions`, so it restarted whenever sessions began or ceased to wait.

## Added

- Device feature: `idle.live` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.IDLE_LIVE`): the runner takes a new value of these two leaves without a restart.
- No field of a contract changes.

## Hub

- `agent_hub.device.decisions.compose` shortens the two leaves only for a device that announced `idle.live`.
- The feature comes from the device row the request holds already, so no statement is added.

## Runner

- `agent_runner.decisions.READ_AT_USE` names the two leaves, which every area reads at each use.
- `agent_runner.decisions.reconcile` holds and keeps a new value of them and asks for no restart; any other changed leaf asks for one as before.

## Compatibility

- An older runner with this hub gets the stored idle times and restarts only when a decision changed.
  One that holds the shorter times when the hub is released restarts once more, for the stored ones.
- This runner with an older hub gets the shorter times as before and takes them without a restart.
- The runner version rises by the raise file `runner_raises/PR-4624.json`, kind `rule`; `MINIMUM` stays.
- The largest announcement is 74 tokens, within the bound of 80 (`agent_hub.device.features.MAX_FEATURES`).
