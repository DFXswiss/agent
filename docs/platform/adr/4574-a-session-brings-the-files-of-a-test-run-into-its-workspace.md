# ADR-4574: A session brings the kept files of a test run into its workspace

Status: Proposed (2026-12-30); extends [ADR-2488](2488-a-test-run-hands-over-result-files.md).

- [KONZEPT](../KONZEPT.md): [E-67](../KONZEPT.md#e-67), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: `workvm_sync` gets the direction `from_run`.
  With `run_id` and `path` it brings the result files an earlier `test.run` of the task kept below that folder to the same path of the session's workspace.

(Numbered after its pull request, `adr/README.md`.)

## The defect

A `test.run` keeps the files it names (ADR-2488), but only a later `test.run` of the task could read them.
Some results belong into a commit, for example the reference images of a visual test, which only a test VM has the cores and the memory to render.
No session could commit them.

## Decision

1. **An existing tool gets a direction, no new tool and no new operation.**
   `workvm_sync` `from_vm` already means "files of a machine into the same path of the workspace, then commit them", and the session's rules, the hook that asks for the draft pull request and the record of the call know it.
   An operation would pass the hub, which carries no file (E-67).
2. **The run is found as for `files_from`.**
   The same lookup decides that the run is one of the session's task and still kept.
   The path of `path` follows the rules of `files`.
3. **The files take the way of `from_vm`.**
   The device merges them with the workspace's folder, and the guest's import checks them again: no link, no `.git`, no protected name, the same limits.
   There are two differences.
   A file that Git ignores arrives, because the run named it.
   A workspace file the run does not have stays, because a run says nothing about what it did not name; `deleted` counts only a file that lies where the run has a folder, or the reverse.
   One loss is the same as with `from_vm`: the import replaces the whole folder with the merged one, and the merge knows only what the guest exported.
   What the export leaves out is gone from the folder afterwards, and neither `deleted` nor `skipped` counts it: links, special files, entries the guest cannot read, `.git`, protected names, names that are no valid path and empty folders.
4. **No machine is used.**
   The files lie on the session's device, so no work VM starts and `target` has no meaning.
5. **Nothing is passed over.**
   The answer names what the run did not keep at, below or above the folder.
   A run whose files are not here and a folder without files are the error `not_found` with the reason.
6. **The content is data.**
   Neither the runner nor the guest reads or runs it, and the execute bit is not taken from the run.
7. **No switch of its own.**
   While `test_run_files` is off no run keeps files, and the call says that none are kept.

## Rejected

- A new operation or a new tool: a second way to do what `workvm_sync` does, with a contract, a right and a rule text of its own.
- The files in the operation's result: they would pass the hub and its store.
- Another target path than the one of the run: a session can name the right path in the run, and one path for both leaves nothing to mix up.

## Compatibility and rollback

- Additive: the argument `run_id` and the fields `missing` and `missing_count` appear with `from_run` only (`contracts/changes/ADR-4574.md`).
- No migration, no route of the hub and no stored form changes.
- Rollback: the release before; kept files go at their time.

## Limits

- The files are on the device of the run's session, as ADR-2488 says under Limits.
  A session of the task on another device, or the session after a move, gets `not_found`, which names that case.
- A file at the top of the workspace cannot be brought back; it belongs into a folder.
- A call that takes longer than the session waits for it is answered `timeout` and goes on, as every `workvm_sync`.
  Its answer does not arrive, so the session does not learn from it what is `missing`; the same call again, while the run is kept, names it.
- A change the session makes in the folder between the export and the import is lost, as with `from_vm`.
