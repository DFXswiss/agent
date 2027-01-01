# CONTEXT-TREE-MODES: a changed execute bit is unsaved work

Repair of #4681, pull request #5176, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 8.

- `guest/session-context-export.request.json`, `trees`: the optional `executable`, the paths of the commit's files with mode `100755` (guest change `CONTEXT-TREE-MODES`).
  The guest counts a tracked file whose execute bit differs, and a link in the place of a tracked file, as `changed` in `unsaved` and answers `workspace_unsaved` when it refuses the export for its conversation.
  A tree without the field is compared by contents only, as before.
- Runner migration `20270101173843_git_tree_executable`: `runner.git_tree.executable`, the executable files of a recorded commit, NULL where nobody knows whether the directory held git's modes.

## Old and new side by side

- An older guest refuses a field it does not know, so the runner sends `executable` only to a guest with the change.
- Where the modes were not compared - an older guest, a directory an older guest imported, or a row of before the migration - the runner reports `workspace: unknown` instead of `git` for the session at rest.
  The hub then keeps the task open (`files_unknown`) until a `github.checkout` on an updated device records the modes.
- `git_unsaved` stays an answer in every case, and the state of the checkpoint itself does not change, so unknown modes hold no switch of a VM.
- An older runner sends no `executable` and leaves the column NULL.
  It compares contents only and still reports `git` after a changed execute bit.
  The hub takes that `git` for unknown, because the report names no `checks` ([SESSION-REST-CHECKS.md](SESSION-REST-CHECKS.md)), and keeps the task open (`files_unknown`) until the runner is updated.
