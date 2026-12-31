# ADR-4681: the hub closes delivered tasks and wakes a task for its open to-dos

Pull request #4681, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md).

- `audit/task.close.json`: the reason `result_delivered` (by `system`), with `at`, the end of the turn that delivered the result, and `pulls` where the task opened pull requests.
- `audit/task.supervision.json`: the optional `todos`, the number of open to-dos a wake or an escalation names; `pulls` is 0 then.
- `enums/attention.json`: the reasons `blocked/ended_early` (the last turn stopped before its work was finished) and `blocked/end_unchecked` (the end of that turn was not checked, so nobody knows; [ADR-4681-session-rest.md](ADR-4681-session-rest.md)).
  Five more `blocked` reasons name why the hub cannot close a finished task: `result_unread` (its agent has not read what its last turn waited for, and the wake for it may still come: at most 75 minutes), `pull_missing`, `terminal_open`, `files_unsaved` and `files_unknown`.
  A client that does not know them shows the generic text of their category.
- No route, no operation and no enum of a device changes: the wake is a notice of the existing kind `supervision` with another text and line, which every runner that takes this kind hands to the session.
- Neither needs a migration beside those of [ADR-4681-session-rest.md](ADR-4681-session-rest.md): `hub.task_supervision.heads` holds `{todo}` entries for such a row, and `hub.task_attention.reason` takes every reason of the form (0021).
- An older hub or client reads both audit rows as before; the new values only appear once this hub writes them.
