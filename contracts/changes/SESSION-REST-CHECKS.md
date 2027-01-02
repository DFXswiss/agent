# SESSION-REST-CHECKS: a report of a rest names what was compared

Follow-up of #5176, pull request #5301, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 8.

- `audit/session.rest.json` and the outbox: the optional `checks` (at least 1), the number of what the runner compared before it said `git`.
  1 stands for the contents and modes of the files, and for a branch at GitHub that names each commit a directory stands on.
  A later fact gets the next number, and the hub asks for it with `agent_hub.tasks.pending.CHECKS`.
- `workspace` is `git_unsaved` also when a directory stands on a commit that was made with `github.commit` and never pushed.
  A push of the task on the same device saves that commit and the ones below it, whichever session pushed.
  A push on another device saves nothing here, since the signed result of a device alone is no proof.
- The runner reports every main session of a task on its device, also one that ended, and no longer the newest one alone.
- `api/device-state.response.json`: `contexts.api` 5 says that the hub takes `checks`.
- Hub migration `20270101185100_session_rest_checks`: `hub.session.rest_checks`, NULL for a report without the number.
- A main session the runner itself ends in the middle of its turn is reported as well: `unknown` at once, and with an answer once its guest gave one.
  The device asks no session that ended by a time of its own.
- Runner migration `20270102005317_rest_commits`: no new column.
  It marks the checkouts of commits that were never pushed, marks the rest of each main session that ended in the middle of its turn, and has each resting session reported again.
  One that did not end and whose VM still exists is checked before that report, or behind it where `20270101234653_rest_modes_proof` took its answer back.
  A session that ended before the update is reported as `unknown` until its VM is deleted, unless its checkpoint was due already.
  Runner migration `20270102052000_former_orchestrators` ends such a due checkpoint where the session may have been the main orchestrator.
- A session that is or was the main orchestrator (`runner.orchestrator_session`) is never asked for a checkpoint, also not after a push or when a request of it is dropped late.

## Old and new side by side

- A report without `checks` is of an older runner, which sees neither a changed execute bit nor an unpushed commit.
  The hub reads its `git` as unknown, and the task stays open (`files_unknown`) until the runner is updated.
- A runner sends `checks` only to a hub with `contexts.api` 5, since an older one rejects an unknown field.
  It reports the rest again once the hub names 5.
- The previous hub code reads and writes `hub.session` without the column.
