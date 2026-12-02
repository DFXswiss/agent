# TICKETS – Jira-like tickets on captured tasks (hub and contracts)

Design in [ADR-455](../adr/455-jira-like-tickets.md); contract changes in
[contracts/changes/TICKETS.md](../../../contracts/changes/TICKETS.md). Decisions taken while building the hub part:

1. **Four kinds, one rule each, as the ADR names them.** `topic.fields`, `label.profile` and `view.profile` follow
   `topic.profile` row for row (org scope, user, `org_member`, `ref` set); `task.fields` follows a user's `task.meta`
   (`wg_write`, `task` set, `session` and `ref` empty). No device writes any of them, and the device pull leaves
   `task.fields` out like `support.info` (`agent_hub.device.pull.NOT_PULLED`): sessions never need the values, so the
   runner's store stays as it is. The org kinds were never pulled (`ORG_KINDS` is a closed list).
2. **The hub checks the form, the clients the meaning.** Unique field names, unique IDs, `min <= max`, an option ID
   that belongs to the field, the view's ownership by the author of the first event of its `ref` and the uniqueness of
   a `unique` text are client rules (the bodies are sealed). The schemas bound every list and string so that a body
   stays far below the ciphertext limit.
3. **View columns are a closed pattern.** `view_column` names the twelve columns of ADR-455 §5 with the keys the task
   row already uses (`assignee`, `github_org`, `github_repo`, `activity`) plus `field:<uuid>`; a client that knows a
   further column needs a contract change, as for every closed list.
4. **`409 conflict` is a new error code.** ADR-455 §4 names it for the same pair and kind under another link ID; no
   existing code meant "this relation exists already" (`id_conflict` is the same ID with other content).
5. **One insert decides every case of a new link.** `INSERT … ON CONFLICT DO NOTHING` under the lock of the task the
   link starts at: inserted, or the stored row with that ID (same fields: the repetition; other fields:
   `id_conflict`), or no row with that ID (the pair and kind exist: `conflict`). A delete holds the link row
   `FOR UPDATE`, so a concurrent delete finds it gone.
6. **`imported` lives in the audit row, not in a column.** A repetition of `POST /v1/tasks` compares it with the
   `task.create` row of the task (`detail ? 'imported'`); the task row stays as ADR-107 left it.
7. **The history needs no new read.** `GET /v1/orgs/{org}/audit?task=` already gives a member the rows of the
   workgroups the member reads, and `event.append` rows carry the task of the event's header. The answer also holds the
   read rows of the task (`read.task`, `read.task.links`, …); the clients skip `read.*`.
8. **No live frame for links yet.** A task page reloads `GET /v1/tasks/{task}/links` after its own change; a frame for
   other open pages can follow without a contract break.
