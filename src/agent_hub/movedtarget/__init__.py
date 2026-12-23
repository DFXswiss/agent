"""The moved-target check on the hub (ADR-497; ADR-1316 P9, decision D-5; ADR-820 D-820-5).

A moved target branch is never a reason to wait: a session that ends its turn with it as the reason is answered by
the platform. Since P9b the runner no longer checks it; the parts are:

- `rule`: the text rule the hub writes and sends (`RULE`, `VERSION`); the guest applies it to the turn's final text,
  which the hub never reads (`agent_guest.moved_target`).
- `routes`: `GET /v1/device/moved-target-rule`, the rule for the runner, which hands it to its sessions' guests;
  `device_state`: `moved_target_rule_version` of `GET /v1/device/state`, so a runner fetches the rule once per version.
- `outbox`: the outbox audit `session.target_moved {rule, at}` a runner carries from the guest becomes a case
  (`hub.moved_target_event`).
- `store` and `jobs`: the job `movedtarget.decide` decides each case from the hub's own state - the pull requests of
  the task in the hub's pull request state (ADR-1137), the legitimate reasons to stop from its operations and
  sessions, and the bound of answers in a row - and orders the answer.
- `agent_hub.notices.moved_target`: the answer reaches the session through the one route of the hub's notices (kind
  `moved_target`), listed only to a runner of `agent_hub.notices.moved_target.MOVED_TARGET_RUNNER` (20) or later;
  an older runner keeps its own check.
"""
