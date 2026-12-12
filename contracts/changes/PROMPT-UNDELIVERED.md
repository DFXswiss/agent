# PROMPT-UNDELIVERED – contract changes

Additive.
An instruction of a person sent to a paused session was lost when the branch keeper's notice resumed the
session: the hub counted the notice's turn as the delivery of the instruction.

## API `GET /v1/tasks/{task}/queue` (`api/objects.json` `queue_prompt`)
- New optional `undelivered {since, reason}` of a queued prompt: present when the prompt is still not delivered 5
  minutes after the hub received it (the watchdog's `PROMPT_SECONDS`) and is not being withdrawn.
  `since` is the end of
  that period; `reason` is `device_offline`, `session_held`, `session_working`, `session_paused`, `session_starting`,
  `not_taken` or `session_ending`.
  Older clients ignore it.

## Outbox `session_transition`
No schema change: a transition into `working` that a prompt of the platform started (a branch keeper notice, a
continuation, the wake of a working mode's driver) carries the reason `platform_prompt` (an `error_code`, allowed before).
The hub does not count such a
transition as a delivered prompt of a person.
