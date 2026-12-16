# SUB-PROGRAM – contract changes

ADR-027 section 3, additive.
While the switch `multi_agent` is on (`src/agent_hub/features.json`), "My subscriptions" shows the caller's own subscription login of the second agent program as a row of its own, shaped like the first program's row (owner decision of 2026-12-14: the second program's credentials are handled exactly like the first program's).
Switched off, the hub reads nothing of it and the answer is the one of before.

- `api/subscriptions-summary.response.json`, `$defs/subscription`: `source` may be `program`, the caller's own subscription login of the second agent program.
  Its `key` is the record's ID, `provider` its provider family, category `workspace`; its reading is the newest the hub keeps of that record, its state and block those of the family's own key, and its `verdict` the hub's verdict of the record by the rule of the first program's records (the record is sealed under the owner's `CK` like them).
  Such a row is placed after the caller's own records, before the token files and the subscriptions of other owners.
- `api/subscriptions-summary.response.json`, `$defs/subscription`: an optional `program {need}` that only a row of source `program` carries: what it needs as `need` of `GET /v1/me/subscriptions` names it for a record (`provider_refused` with `blocker` `manual` while the family's key is blocked, `unreadable` for an unreadable reading, else null).
  It asks the caller to act exactly when that need names a blocker, in `owner_requests` and in `subscription_requests` of `api/me-attention-summary.response.json`.
- The groups of a section, the lines of the preview and of `ahead`, and the lines of the course are per category and provider, as the schema always allowed: the row's figure stands in a group and a line of its provider, never in the line of the first program, while the totals of a section count every provider of its category.
  The course line of the second program is computed from the samples the hub keeps of its readings, apart from the first program's.
- A web client of an older release leaves a row of source `program` out (its parser drops a subscription whose `source` it does not know), so the row is not listed and its key in `owner_requests` names no listed row: its figure "Action needed" counts only the rows it lists.
  It shows the section's totals, which count the row, and the group and the lines of the second program's provider by the provider's ID.
- An agent tool of an older release names a row of source `program` "unnamed" in `accounts`, and its category's line and `free_again` and `not_recovering` take the first line of the category's preview alone.
  The agent tool of this release names the row by its provider and reads every line of a category's preview (`preview_lines`).

The fixture `fixtures/api/subscriptions-summary.response/valid/second-program.json` is an answer of the hub with both programs' own subscriptions, written by `tests/platform/hub/models/test_subscription_summary_program.py`.
