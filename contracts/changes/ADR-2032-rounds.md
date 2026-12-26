# ADR-2032 (the outcome round takes covered links from the hub's state) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.contexts.watch`); consumer: the runner's conflict watch and outcome round (`agent_runner.github.watch`, `agent_runner.contexts.outcomes`).

## `api/device-pr-watch.response.json`

Two new optional fields of an item's `pull` (`GET /v1/device/pr-watch`), present together and only while the switch `rounds_from_hub` is on and the reader's row is at most `FRESH_S` (120 seconds, `agent_hub.pulls.device_pull`) old, by the newer of `hub.core_pull.read_at` and `hub.core_repo.reconciled_at` (ADR-1490).
`ended_at` is GitHub's time of the merge of a merged pull request (`hub.core_pull.merged_at`), null for any other state or without such a time.
`served_until` is the hub's time until which a device may take that state: the time of the reader's row plus `FRESH_S`.
A runner of this change takes a merge with its time, or the open state, as the outcome of the link instead of reading the pull request at GitHub, until `served_until` by its clock.
A close, an item without the fields (an older hub, the switch off, an outdated row) and a state whose `served_until` passed it reads at GitHub as before.
A runner before this change ignores both fields.
While the switch `pr_outcomes_book` is on, the hub names both fields as well, by the same rule.

Two more optional fields of an item's `pull`, present together and only while the switch `pr_outcomes_book` is on, whatever the age of the reader's row.
`covered` is always true: the hub covers the outcome of the link and books it itself (`agent_hub.tasks.hub_booking`).
`covered_ended_at` is GitHub's time of the merge of a merged pull request (`hub.core_pull.merged_at`) whatever the age of the reader's row, because a merge is final.
For a closed pull request it is GitHub's time of the close (`closed_at`) only while the reader's row is current, together with `served_until`, because a pull request may be reopened and an outdated close never counts as ended.
It is null while open, for a close from an outdated row and without such a time.
A runner of this change reads nothing of a covered link at GitHub: it takes a merge with its time, a close with its time and the open state only until `served_until`, and otherwise logs that nothing is current and asks again next round.
It keeps the link covered while the newest assignment names it covered, and reads it as before once the assignment names it without `pull` (its reader's state no longer served) or no longer names it at all, unless the hub named its merge; it logs once why the coverage ended (`pr_outcome_uncovered`).
A reopen reaches it as the open state of the same link.
A runner before this change ignores both fields.

## `config.response.json`

New optional feature `rounds_from_hub`; absent from a hub older than the feature, which a client reads as off.
