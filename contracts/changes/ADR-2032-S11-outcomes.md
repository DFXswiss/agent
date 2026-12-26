# ADR-2032 S11 (the outcome round takes the end of a pull request from the hub) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.pulls.device_pull`); consumer: the runner (`agent_runner.github.hubpull.outcome`).

## `api/device-core-pull.response.json`

New optional field `ended_at` in `facts`: GitHub's time of the merge of a merged pull request or of the close of a closed one, null for an open one or when the hub keeps none.
A hub before this change sends no `ended_at`; the runner then reads the end of the pull request at GitHub as before.
An older runner reads the answer unchanged, since it takes only the fields it knows.
Fixture `api/device-core-pull.response/valid/facts-ended.json`.
