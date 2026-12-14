# TICKETS – Jira-like tickets on captured tasks (hub and contracts)

Design in [ADR-455](../adr/455-jira-like-tickets.md); contract changes in
[contracts/changes/TICKETS.md](../../../contracts/changes/TICKETS.md).
Decisions taken while building the hub part:

1. **Four kinds, one rule each, as the ADR names them.**
   `topic.fields`, `label.profile` and `view.profile` follow
   `topic.profile` row for row (org scope, user, `org_member`, `ref` set); `task.fields` follows a user's `task.meta`
   (`wg_write`, `task` set, `session` and `ref` empty).
   No device writes any of them, and the device pull leaves
   `task.fields` out like `support.info` (`agent_hub.device.pull.WG_KINDS` leaves both out): sessions never need the values, so the
   runner's store stays as it is.
   The org kinds were never pulled (`ORG_KINDS` is a closed list).
2. **The hub checks the form, the clients the meaning.**
   Unique field names, unique IDs, `min <= max`, an option ID
   that belongs to the field, the view's ownership by the author of the first event of its `ref` and the uniqueness of
   a `unique` text are client rules (the bodies are sealed).
   The bounds keep the largest body below the ciphertext
   limit of 256 KiB (`max_ct_bytes`), counted with every character escaped as `\u0001` (6 bytes): a `topic.fields`
   holds at most 50 fields of at most 50 options each and at most 400 options together (the total is a client rule,
   `options_too_many`; largest body about 197 000 bytes), a `task.fields` at most 50 values, texts of at most 500
   characters and multi-choice values of at most 50 option IDs (about 153 000 bytes), a `view.profile` at most 20 field
   filters of at most 50 options and a text of at most 200 characters each, next to its 100 columns, widths and titles
   and 200 collapsed groups (about 137 000 bytes).
   Every largest body stays below 80 % of the limit.
   `tests/platform/contracts/test_ticket_sizes.py` builds the
   largest bodies and checks them against the limit.
3. **View columns are a closed pattern.**
   `view_column` names the twelve columns of ADR-455 §5 with the keys the task
   row already uses (`assignee`, `github_org`, `github_repo`, `activity`) plus `field:<uuid>`; a client that knows a
   further column needs a contract change, as for every closed list.
4. **`409 conflict` is a new error code.**
   ADR-455 §4 names it for the same pair and kind under another link ID; no
   existing code meant "this relation exists already" (`id_conflict` is the same ID with other content).
5. **One insert decides a new link.**
   Both task rows are locked `FOR UPDATE` in the order of their IDs first; then a
   stored row with the link ID answers (same fields: the repetition; other fields: `id_conflict`) – read under the
   locks, so a concurrent create of the same ID is seen.
   Otherwise the bound of
   1000 links per task is counted under these locks, and `INSERT … ON CONFLICT DO NOTHING` either inserts or meets
   `task_link_pair` (the pair and kind exist either way round: `conflict`).
   A delete holds the link row `FOR UPDATE`,
   so a concurrent delete finds it gone.
6. **`imported` lives in the audit row, not in a column.**
   A repetition of `POST /v1/tasks` compares it with the
   `task.create` row of the task (`detail ? 'imported'`); the task row stays as ADR-107 left it.
7. **The history needs no new read.**
   `GET /v1/orgs/{org}/audit?task=` already gives a member the rows of the
   workgroups the member reads.
   Both clients ask for the task's own actions only (`&action=task`: every `task.*` row,
   ADR-455 §1) and take the changes of the sealed fields from the task's `task.meta` and `task.fields` events, so
   neither the `event.append` rows (they carry the task of the event's header too) nor the read rows (`read.task`,
   `read.task.links`, …) reach the history.
8. **No live frame for links yet.**
   A task page reloads `GET /v1/tasks/{task}/links` after its own change; a frame for
   other open pages can follow without a contract break.
