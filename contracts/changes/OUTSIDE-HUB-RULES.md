# OUTSIDE-HUB-RULES – contract changes

ADR-027 section 3.
[Pull request records](../../docs/platform/pull-request-records.md), "The hub acts outside the core repositories": while the hub acts outside the core repositories, the session rules and the coordinator's hand-back name its own light checks, Ready and merge of such a pull request instead of a person's.
Additive: every request and every answer valid before stays valid and means the same; while the switch `pull_records_outside_hub` is off a session reads exactly the rules before this change.
No route, event kind, operation or table changes.

## `limits` of `GET /v1/device/state` (`contracts/api/device-state.response.json`)

- One optional boolean beside `limits.hub_self_merge`: `limits.pull_records_outside_hub`, true while the hub's switch of that name is on and false while it is off.
- The runner keeps it with the other switches of the rules (`agent_runner.rules.switches.take`); absent, from an older hub, it is off.
- `limits.api` stays as it is: no registration changes with the field, and the runner reads past an unknown field of `limits`.
- The answer adds no database statement: the value comes from the hub's switches alone.

## `harness.rule_switches` of `POST /v1/sessions` (`contracts/guest/sessions-create.request.json`)

- The array may name `pull_records_outside_hub`; the guest renders the blocks of the rules file with it (`agent_guest.harness.switched`), which apply only together with `pull_records` and `pull_records_all_repositories`.
- The guest change is `OUTSIDE-HUB-RULES` (`src/agent_guest/contract_changes/OUTSIDE-HUB-RULES.json`): the runner sends that name only to a guest with that change, whose contract's enum holds it; an older guest keeps that block off and reads a person's Ready and merge outside the core repositories, as before.
- `harness_version` stays the SHA-256 of the rules file, whichever switches are on.
- Fixtures: valid `rule-switches-outside-hub.json`.

## The coordinator's hand-back

- While `pull_records`, `pull_records_all_repositories` and `pull_records_outside_hub` are on (`agent_hub.records.outside_read.acting`), steps 2 and 2a of a job `hand_back` name the hub's own light checks, Ready and merge outside the core repositories (`agent_hub.coordinator.texts.HAND_BACK_STEP_OUTSIDE_HUB`, `HAND_BACK_OUTSIDE_HUB`).
- With `pull_records_outside_hub` off they are the texts before, word for word (`HAND_BACK_STEP_OUTSIDE`, `HAND_BACK_OUTSIDE`).

## Roll-out

Release the guest image and the runner with this change, then the hub; only then may the switch `pull_records_outside_hub` be turned on.
A guest image without the change keeps the rules of a person's Ready and merge outside the core repositories while the switch is on, because the runner leaves the name out for it.
