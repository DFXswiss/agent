# RECORDS-RULES – contract changes

ADR-027 section 3.
[Pull request records](../../docs/platform/pull-request-records.md), "The one activation" point 2: the session rules state the record of a review, the classes of finding, the to-do list of a task and the end of the review comments by the hub's switches `pull_records`, `finding_classes`, `task_todos` and `records_decide`.
Additive: every request and every answer valid before stays valid and means the same; while every switch is off a session reads exactly the rules before this change.
No route, event kind, operation or table changes.

## `limits` of `GET /v1/device/state` (`contracts/api/device-state.response.json`)

- Three optional booleans beside `limits.finding_classes`: `limits.pull_records`, `limits.task_todos` and `limits.records_decide`, each true while the hub's switch of that name is on and false while it is off.
- The runner keeps those of the four that are exactly true with every device state it fetches (`agent_runner.rules.switches.take`); absent, from an older hub, each is off.
- `limits.api` stays 12: no registration changes with the fields, and the runner reads past an unknown field of `limits`.
- The answer adds no database statement: the values come from the hub's switches alone.

## `harness.rule_switches` of `POST /v1/sessions` (`contracts/guest/sessions-create.request.json`)

- An optional array of the switches that are on, each of the four at most once and at least one; the guest renders the rules file with the blocks of these switches (`agent_guest.harness.switched`).
- The guest change is `RECORDS-RULES` (`src/agent_guest/contract_changes/RECORDS-RULES.json`): the runner sends the field only to a guest with that change and only while a switch is on, so a request without a switch on is the one before this change, and an older guest, whose contract is closed, never gets it.
- An older guest keeps the rules file of its own image, which has no blocks: the rules before the records.
- `harness_version` stays the SHA-256 of the rules file, whichever switches are on.
- Fixtures: valid `rule-switches.json`; invalid `rule-switches-unknown.json`.
