# PENDING-UNANSWERED – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

## Guest journal

Producer: the guest; consumer: the runner (`src/agent_guest/contract_changes/PENDING-UNANSWERED.json`).

- `guest/journal/record.json` `guest.error` codes: `pending_unanswered` - a read (`platform.query`) or work VM or
  browser call (`workvm.call`) of the session got no answer within its tool's only wait (at most 33 s); the guest ended
  the call at that time limit (its pending row is removed, a later answer of the runner is refused `not_found`).
  Before, such a call stayed waiting and ended an hour later as `pending_expired`, which remains for the calls that
  still wait that long.
  It reaches the task as `session.error` (web text in `guest-error.*.json`).
  An older runner records the code only in its log.

## Guest control socket (internal, no contract file)

- `pending.wait` takes the optional `final: true` (the tool's only wait for a read or work VM call): a call still
  unanswered at the time limit ends as above; an answer stored meanwhile is returned instead.
