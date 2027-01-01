# ADR-4681: what a device proves about a session at rest

Pull request #4681, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) sections 7 and 8.

## The end of a turn was checked

- `guest/journal/record.json`, `session.state`: the optional `early_stop_checked`, the version of the hub's early-stop rule the guest applied to the final text of that turn without a finding (guest change `REST-CHECKED`).
  A record names `early_stop` or `early_stop_checked`, never both, and neither when the rule was not applied.
- `audit/session.turn_checked.json` and the outbox: the runner carries it as `session.turn_checked {rule}` for the turn end of a main session.
  It enqueues the report right after the `idle` transition of that turn, so the hub binds it to the session's newest transition and stores nothing when that one is no `idle`.
- Hub migration `20261231220800_session_turn_checked`: `hub.session.checked_turn_seq`, the transition of the newest turn end that was checked.
- The attention reason `blocked/end_unchecked` says that nobody checked this turn, whatever runner the device has.

## A session at rest

- `audit/session.rest.json` and the outbox: the runner reports a main session of a task at rest as `session.rest {workspace, terminal}`: at first the newest one, since [SESSION-REST-CHECKS.md](SESSION-REST-CHECKS.md) every one.
  - `workspace`: `git` (git holds every file, or there is none), `git_unsaved` or `unknown`, from the checkpoint of that rest.
  - `terminal`: whether a person's terminal is attached.
  - It is sent once per rest after the checkpoint, and again when an answer changes.
- `api/device-state.response.json`: `contexts.api` 3 says that the hub takes it.
- Hub migration `20261231220900_session_rest`: `hub.session.rest_seq` (the transition the report is about), `rest_workspace`, `rest_terminal` and `rest_at`.
- Runner migration `20261231150500_rest_reported`: `runner.context_session.rest_reported`, the last report of this rest, and `workspace_state`, the newest answer of this rest about the workspace.
- `guest/error.response.json`: `detail.cause` of a context export with `trees` that is refused `state_conflict` or `size_exceeded` for its conversation is `workspace_clean` or `workspace_unsaved` (guest change `REST-CHECKED`).
  The runner keeps it as the answer of the rest, so a finished turn without a savable conversation is not `unknown` for ever.
  An older guest names none and stays `unknown`; an older runner logs the cause only.
- `enums/attention.json`: the `blocked` reasons `result_unread`, `pull_missing`, `terminal_open`, `files_unsaved` and `files_unknown`.

## A terminal holds the task before it is paired (pull request #5172)

- `audit/session.rest.json` and the outbox: the optional `attaches`, how many terminals of a person the device granted on the session until this report.
- `GET /v1/device/terminal/{request}`: the optional header `Agent-Terminal-Attach: <session>:<number>`.
  The hub stores the number before it pairs the tunnel, and closes the task by itself only after a report whose `attaches` is at least as great.
  A malformed header, a session that is no main session of the device and a closed task refuse the join.
- `api/device-state.response.json`: `contexts.api` 4 says that the hub does both.
- Hub migration `20270101120600_session_terminal_hold`: `hub.session.terminal_attaches` and `rest_attaches`.
- Runner migration `20270101120500_terminal_attaches`: `runner.context_session.terminal_attaches` and `terminal_open`.
- Old and new side by side: a report without `attaches` closes no task, and a runner tells a hub with `contexts.api` 3 `unknown` instead of `git`, without `attaches`.
  An older hub ignores the header.
- The hub's answer to that join carries `Agent-Terminal-Held: <number>` once the number is stored (pull request #5322); it is absent for a join without `Agent-Terminal-Attach`.
  A runner sends the window the step `terminal` for a main session only after it.
  Without it the hub is of an older release, and the runner answers `failed` with the existing code `flow_unavailable` (also named in `requests/objects.json`); a hub out of reach is `upstream_unreachable`.
  Every window knows both codes.
  An older runner ignores the header.

## An end nobody proved is no result

- `api/objects.json`, `attention_row`: `agent_state` and `since_kind` add the word `unknown`, for `end_unchecked` and the five reasons above.
  Such a task counts in the situation `stuck`, never in `result`; its `next_action` is null and it starts no notification.
- `api/task-glance.response.json`: `state` adds `unknown` for such a task.
- The hub and the web client are released together, as [ATTENTION-STATE.md](ATTENTION-STATE.md) says: an older web client refuses a record with a word it does not know.

## Old and new side by side

- An older guest or runner sends no report: its turns stay unchecked and its rests unproven, and the hub closes no task on them.
- An older hub rejects the one unknown outbox item `session.turn_checked`; the transition before it and every other item of the push are stored.
- A runner sends `session.rest` only to a hub with `contexts.api` 3, and reports the sessions at rest once the hub is updated.
- The previous hub code reads and writes `hub.session` without the columns.
