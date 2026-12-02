# DRAFT-PR – contract changes

ADR-027 section 3 (additive). Rule: [docs/pull-request-lifecycle.md](../../docs/pull-request-lifecycle.md), "Draft
publication" - a task that will change a repository opens its draft pull request before any code is written (branch,
one signed initial commit, push, draft). Observed 2026-12-02: task sessions wrote code for 30 to 60 minutes without a
pull request because the old rule waited for their first commit.

## Operation `github.commit`

- `ops/objects.json#/$defs/params_github_commit` gains the optional `allow_empty: true` (const, like `merge`): a
  commit without a change keeps the parent's tree instead of the refusal `no_changes` - the signed initial commit of
  the draft. Fixtures `github.commit.params/valid/allow-empty.json`, `invalid/allow-empty-false.json`.

## Guest journal (guest → runner)

- Kind `session.pr_missing {since, at}` (`guest/journal/session.pr_missing.json`,
  `guest/journal/record.json#/$defs/body_session_pr_missing` and its `record` alternative, `guest/journal/INDEX.json`):
  the session's task changed a repository - a file written below `repos/<owner>/<name>/` of the workspace, or a
  `github.commit` / `github.push` it requested - for ten minutes (`agent_guest.draftpr.LIMIT_SECONDS`) without a pull
  request of the task for it; `since` is the first such change. At most one per task and repository on a VM.

## Hook answers (guest → session)

- No schema change. The instruction to open the draft now (with the first change) and the note that the task is
  flagged (after the limit) are `PostToolUse` `additionalContext` texts that start with the session notice prefix, so
  they are `mcp/objects.json#/$defs/session_notice` (and `hook_context`) as they stand; a ping notice may follow.

## Outbox (runner → hub)

- Audit action `session.pr_missing` (`enums/outbox-audit-actions.json`, `enums/audit-actions.json` group `runner`,
  `audit/session.pr_missing.json`, the `body_audit` alternative in `outbox/objects.json` with `task_id` and
  `session_id` required): detail `{since}` - a time only, never a repository, branch or path.

## API

- `api/objects.json#/$defs/task_row` gains the optional `pr_missing_since` (time): the earliest
  `session.pr_missing` of the task's sessions while the task has no linked pull request (`hub.pr_link`) that is open
  or merged (a link whose `outcome` is `closed` does not count); absent otherwise. The task list shows the badge "No PR" / "kein PR" with that time.

## Data

- Hub migration `0061_pr_missing`: `hub.session.draft_missing_since timestamptz NULL` (the first report of a session
  stays; no hub column is named after pull requests, `tests/platform/hub/test_schema.py`). No guest table: the guest keeps its per-task state in `guest_meta` (key `draft_pr:<task_id>`).

## Compatibility

Additive. An older hub refuses the new audit action as the content of that one item (`outbox.rejected`, the
sequence continues), so the runner sends it without a device-state switch; the task is then simply not flagged. An
older runner has no handler for the new journal kind and skips the record with a fact line. An older guest never
writes it and never instructs. An older web ignores `pr_missing_since`. An older runner refuses `allow_empty` in its
formal checks (`params_invalid`).
