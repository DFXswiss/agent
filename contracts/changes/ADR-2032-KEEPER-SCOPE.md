# ADR-2032 KEEPER-SCOPE – contract changes (the scope of the conflict watch's early rounds)

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.features`, the configuration route, `agent_hub.operations.device_state`); consumers: every client reading the hub's features, and the runner (`agent_runner.github.events.publish`).

## API (`api/`)

- `config.response.json` gains `features.keeper_event_scope` (boolean), absent from an older hub, which a client reads as off.
- `device-state.response.json` gains `limits.keeper_event_scope` (boolean), the hub's switch of that name.
- While it is true, a round of the device's conflict watch that `push` or `pull_request` events woke before its full round is due reads only the links of the repositories those events named, and a full round reads every link at the later of 120 s after the previous full round started and 15 s after the previous round ended.
- No round starts sooner than 15 s after the previous round ended, as without the switch.
- `limits.api` stays 12: no registration changes.

## Compatibility

- An older runner ignores the field and reads every link in every round, as before.
- A runner of this change reads an absent field, as from an older hub, as off: every round reads every link, as before.
