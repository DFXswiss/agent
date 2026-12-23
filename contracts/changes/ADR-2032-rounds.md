# ADR-2032 (the background rounds take covered links from the hub's state) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.contexts.watch`); consumer: the runner's conflict watch and outcome round
(`agent_runner.github.watch`, `agent_runner.contexts.outcomes`).

## `api/device-pr-watch.response.json`

New optional field `ended_at` of an item's `pull` (`GET /v1/device/pr-watch`), present only while the switch
`rounds_from_hub` is on: GitHub's time of the merge of a merged and of the close of a closed pull request as the hub's
reader keeps it (`hub.core_pull.merged_at`, `closed_at`), null while it is open or the reader holds no such time.
A runner of this change takes a named end, or an open state of a recent round, as the outcome of the link instead of
reading the pull request at GitHub; without the field (an older hub, the switch off) it reads as before, and a runner
before this change ignores the field.
While the switch is on, `text_mark` leaves out the base tip, so `text_due` no longer turns true for a base that only
moved; every runner follows `text_due` as before.

## `config.response.json`

New optional feature `rounds_from_hub`; absent from a hub older than the feature, which a client reads as off.
