# NOTICES-ONE-TURN – notices of the platform that wait together arrive in one turn

ADR-027 section 3.
Additive.
Pull request #5761; decision: [ADR-5761](../../docs/platform/adr/5761-notices-that-wait-together-arrive-in-one-turn.md).

## Guest: change `NOTICES-ONE-TURN`

- `POST /v1/sessions/{id}/prompts` takes `shared` (`guest/session-prompts.request.json`): true marks a notice that may share its turn.
  A guest without the change answers it `400 request_invalid`.
- When a shared notice is next for the session, the shared ones directly behind it go with it as one text, each complete and numbered, in the order of their arrival.
  Any other prompt between two of them ends the group.
- The journal keeps one record per notice: `session.state` `prompt_accepted` or `prompt_refused` with its own `prompt_id` and `attempt`, as before.
  One `session.hook` `UserPromptSubmit` stands before the `prompt_accepted` records of one turn.
- The hook context of that turn holds the sender line of every notice, each different one once, a blank line between two of them (`mcp/objects.json#/$defs/speaker_context`; its pattern allowed that before).
- With `first` or `turn`, `shared` says nothing: such a prompt has a turn of its own.

## Runner

- It marks the notices ADR-5761 names, and only to a guest with the change (`guest_features.SHARED_TURN`).
- It reads several `prompt_accepted` of one turn as it reads one: each settles its own notice, and each counts in the session's number of accepted prompts, in the guest as in the runner.
- The runner version rises by the raise file `runner_raises/PR-5761.json` of both packages (kind `rule`); the minimum runner version stays.

## Compatibility

- Old runner, new guest: nothing is marked, and every prompt has a turn of its own.
- New runner, old guest: the field is left out, and every prompt has a turn of its own.
- Hub: unchanged.
  It gets one transition to `working` per turn, and the outcome of each notice from the device.
