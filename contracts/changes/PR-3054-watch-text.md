# PR-3054 (the watch takes the hub's own judgement of a title and text) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.contexts.watch_text`); consumer: the runner's conflict watch (`agent_runner.github.watch`).

## `api/device-pr-watch.response.json`

Two new optional fields of an item's `pull` (`GET /v1/device/pr-watch`), both only while `text_due` holds, the switch `rounds_from_hub` or `pr_outcomes_book` is on and the reader's row is at most `FRESH_S` (120 seconds) old.
`text_kept` is always true: the hub judged the title and text itself, on facts built for exactly this head and base after the reader's newest change of the pull request, and they keep the rule.
A runner of this change reports `text` empty under `text_mark` and reads nothing at GitHub.
`changed_files` is the reader's count of the changed files of exactly `head_sha`.
A runner of this change takes it while GitHub has not counted them, instead of a read of its own.
`text_due` is false for a bounded time while the hub's own judgement of a moved state is outstanding.
A runner before this change ignores both fields and judges the title and text at GitHub while `text_due` holds.
