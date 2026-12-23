"""The early-stop check on the hub (pull request #2194, the owner's order of 2026-12-23; the pattern of the moved-target
check, ADR-1316 D-5, `agent_hub.movedtarget`).

A main session works its task through: it ends its turn only when everything it can do itself is done. A session that
ends its turn earlier - with a question in plain text, an announced next step or work it names as still open - is
continued by the platform within a bound, while the switch `work_through` is on. The parts are:

- `rule`: the text rule the hub writes and sends (`RULE`, `VERSION`); the guest applies it to the turn's final text and
  to the last instruction of a person, which the hub never reads (`agent_guest.early_stop`).
- `routes`: `GET /v1/device/early-stop-rule`, the rule for the runner, which hands it to its main sessions' guests;
  `device_state`: `early_stop_rule_version` of `GET /v1/device/state`, so a runner fetches the rule once per version.
- `outbox`: the outbox audit `session.stopped_early {rule, cause, at}` a runner carries from the guest becomes a case
  (`hub.early_stop_event`) with the device that reported it.
- `store` and `jobs`: the job `earlystop.decide` decides each case from the hub's own state - the session's place, the
  legitimate reasons to stop and the bound of continuations per instruction of a person - and orders the continuation.
- `agent_hub.notices.early_stop`: the continuation reaches the session through the one route of the hub's notices (kind
  `early_stop`), listed only to the device that reported the case: its runner carries this change.
"""
