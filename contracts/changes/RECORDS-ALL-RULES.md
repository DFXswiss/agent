# RECORDS-ALL-RULES – contract changes

ADR-027 section 3.
[Pull request records](../../docs/platform/pull-request-records.md), "Light checks, Ready and the prompts outside the core repositories": while the hub keeps pull requests outside the core repositories, the session rules ask for the review record of such a pull request instead of the review comment.
Additive: every request and every answer valid before stays valid and means the same; while the switch is off a session reads exactly the rules before this change.
No route, event kind, operation or table changes.

## `limits` of `GET /v1/device/state` (`contracts/api/device-state.response.json`)

- One optional boolean beside `limits.records_decide`: `limits.pull_records_all_repositories`, true while the hub's switch of that name is on and false while it is off.
- The runner keeps it with the other switches of the rules (`agent_runner.rules.switches.take`); absent, from an older hub, it is off.
- `limits.api` stays as it is: no registration changes with the field, and the runner reads past an unknown field of `limits`.
- The answer adds no database statement: the value comes from the hub's switches alone.

## `harness.rule_switches` of `POST /v1/sessions` (`contracts/guest/sessions-create.request.json`)

- The array may name `pull_records_all_repositories`; the guest renders the block of the rules file with it (`agent_guest.harness.switched`), which applies only together with `pull_records`.
- The guest change is `RECORDS-ALL-RULES` (`src/agent_guest/contract_changes/RECORDS-ALL-RULES.json`): the runner sends that name only to a guest with that change and leaves it out for a guest with `RECORDS-RULES` alone, whose contract's enum does not hold it, so such a guest keeps that block off and renders the other switches as before.
- `harness_version` stays the SHA-256 of the rules file, whichever switches are on.
- Fixtures: valid `rule-switches-all-repositories.json`.

## The coordinator's hand-back

- While `pull_records` and `pull_records_all_repositories` are on, the text of a job `hand_back` adds the step of the records outside the core repositories (`agent_hub.coordinator.texts.HAND_BACK_OUTSIDE`); off, it is the text before, word for word.
- Changed (#2434): while both are on, step 2 of the hand-back asks for no review comment, Ready or merge of a pull request outside the core repositories (`texts.HAND_BACK_STEP_OUTSIDE`).
- Changed (#2434): the step of the records says that `not_core` (no row, or another task than the row's) keeps the review a comment, that `stale_head` is given once more and at most twice in all, and that the merge is a person's.
