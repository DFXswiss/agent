# NO-HANDOVER – no session hands anything to a person

ADR-027 section 3.
Additive, except that `person.request` of a session is no longer carried out.
Decision: [ADR-2911](../../docs/platform/adr/2911-sessions-ask-nothing-open-steps-for-a-person.md), amended by #3282; it has no feature switch.

## Operations
- `person.request` stays in the contract and is refused like `human.question` and `human.approval`: a main session's `rejected` with `question_needs_reason` (hub check H4a, before it the runner's pre-check), a subagent's `denied` with `rights_denied` (check H4).
  Its `reason` changes nothing.
- The registration field `person_request` stays for `task.capture`; an older runner still sends it with a `person.request`, which is refused.

## Guest: change `NO-HANDOVER`
- `mcp/hook-deny-reasons.json` and `mcp/objects.json#/$defs/deny_reason`: the sentence of `question_needs_reason` says to do the work and to hand nothing to a person.

## Early-stop rule: version 5
- The form of the rule (`guest/objects.json#/$defs/early_stop_rule`) stays, so an older guest applies it too.
- A line `Open for a person: ...` is no longer taken out before the text is read; it, an offered choice and work parked on a person are the kind `open`.
- A line `Other work worth doing: ...` is taken out only while it parks nothing on a person.
- The hub's decision knows neither a question nor an open step as a legitimate reason any more; the stored reasons stay readable.

## Booking of a finished task
- `task.complete` is booked also while a question or an open step from before is open, and so is a task whose pull requests all ended while such a question is open.

## Compatibility
- A new hub with an older runner: its sessions still read of the open step in their rules; the hub refuses the operation with a code the runner knows.
- A new runner with an older hub: the runner refuses the operation itself; the older hub still hands its version of the early-stop rule.
- Steps captured before stay in `GET /v1/me/open-steps` until they are closed, and their close still pings the session.
- The runner change rides on `runner_raises/PR-3282.json` (kind `rule`); `MINIMUM` does not rise.
