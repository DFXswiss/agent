# DRAFT-PR – contract changes

ADR-027 section 3 (additive).
Rule: [docs/pull-request-lifecycle.md](../../docs/pull-request-lifecycle.md), "Draft
publication" - a task that will change a repository opens its draft pull request before any code is written (branch,
one signed initial commit, push, draft).
Observed 2026-12-02: task sessions wrote code for 30 to 60 minutes without a
pull request because the old rule waited for their first commit.

## Operation `github.commit`

- `ops/objects.json#/$defs/params_github_commit` gains the optional `allow_empty: true` (const, like `merge`): a
  commit without a change keeps the parent's tree instead of the refusal `no_changes` - the signed initial commit of
  the draft.
  Fixtures `github.commit.params/valid/allow-empty.json`, `invalid/allow-empty-false.json`.

## Guest journal (guest → runner)

- Kind `session.pr_missing {since, at}` (`guest/journal/session.pr_missing.json`,
  `guest/journal/record.json#/$defs/body_session_pr_missing` and its `record` alternative, `guest/journal/INDEX.json`):
  the session's task made its first change of a repository - a file written below `repos/<owner>/<name>/` of the
  workspace (with a file tool, or brought back with `workvm_sync` `from_vm`), or a `github.commit` with a change the platform accepted (`succeeded`/`duplicate` with `files_changed` above
  0, or `pending` without `allow_empty`; the signed empty initial commit is no change) - for which the guest knows no
  pull request of the task; `since` = `at` = that change.
  At most one per task and repository on a VM.
  The guest reads
  only the arguments of `workvm_sync`, not its result: a sync `from_vm` into a checkout counts even when it brought
  nothing back, so a reading-only task keeps its build output and reports outside `repos/` (RULES.md says so).

## Hook answers (guest → session)

- No schema change.
  The instruction to open the draft now is a `PostToolUse` `additionalContext` text that starts with
  the session notice prefix, so it is `mcp/objects.json#/$defs/session_notice` (and `hook_context`) as it stands; a
  ping notice may follow.

## Outbox (runner → hub)

- Audit action `session.pr_missing` (`enums/outbox-audit-actions.json`, `enums/audit-actions.json` group `runner`,
  `audit/session.pr_missing.json`, the `body_audit` alternative in `outbox/objects.json`): detail `{since}` - a time
  only, never a repository, branch or path.
  The hub needs `session_id` (`request_invalid` otherwise, like the restore
  outcomes).

## API

- `api/objects.json#/$defs/task_row` gains the optional `no_pr_at` (time): the earliest `session.pr_missing` of the
  task's sessions plus ten minutes (`agent_hub.sessions.rows.NO_PR_AFTER`), while the task is open and has no linked pull request
  (`hub.pr_link`) that is open or merged (a link whose `outcome` is `closed` does not count); absent otherwise.
  The task
  list shows the badge "No PR" / "kein PR" from that time on.
  A change of a task's links (a device's link, a person's
  link or unlink, an outcome) sends the task's `task` frame when it carries a reported first change.
  A pull request
  linked to another task (the device's link answers `409 id_conflict`, a person's `created: false`) does not clear
  the mark of this task: the mark counts the task's own pull requests.
- `POST /v1/device/pr-links` also accepts a subagent session (before: `400 request_invalid` at `/session_id`), so the
  pull request a subagent opens clears its task's mark; the runner already registered every pull request with the
  session that opened it.
  A runner that never sends a subagent's link sees no change.

## Data

- Hub migration `0066_pr_missing`: `hub.session.draft_missing_since timestamptz NULL` (the first report of a session
  stays; no hub column is named after pull requests, `tests/platform/hub/test_schema.py`).
  No guest table: the guest
  keeps its per-task state in `guest_meta` (key `draft_pr:<task_id>`).

## Compatibility

Additive.
An older hub refuses the new audit action as the content of that one item (`outbox.rejected`, the
sequence continues), so the runner sends it without a device-state switch; the task is then simply not marked.
An
older runner has no handler for the new journal kind and skips the record with a fact line.
An older guest never
writes it and never instructs.
An older web ignores `no_pr_at`.
An older runner refuses `allow_empty` in its formal
checks (`params_invalid`).
