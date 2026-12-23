# ADR-2032 (the outcome round takes covered links from the hub's state) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.contexts.watch`); consumer: the runner's conflict watch and outcome round
(`agent_runner.github.watch`, `agent_runner.contexts.outcomes`).

## `api/device-pr-watch.response.json`

New optional field `ended_at` of an item's `pull` (`GET /v1/device/pr-watch`), present only while the switch
`rounds_from_hub` is on and the reader's row is at most 600 seconds old (the newer of `hub.core_pull.read_at` and
`hub.core_repo.reconciled_at`, ADR-1490): GitHub's time of the merge of a merged pull request (`hub.core_pull.merged_at`),
null for any other state or without such a time.
A runner of this change takes a merge with its time, or the open state of a recent round, as the outcome of the link
instead of reading the pull request at GitHub; a close, and an item without the field (an older hub, the switch off, an
outdated row), it reads at GitHub as before.
A runner before this change ignores the field.

## `config.response.json`

New optional feature `rounds_from_hub`; absent from a hub older than the feature, which a client reads as off.
