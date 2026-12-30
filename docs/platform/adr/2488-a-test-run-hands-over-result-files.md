# ADR-2488: A test run hands over named result files, and a later run of the task takes them

Status: Proposed (2026-12-24); behind the switch `test_run_files` (`src/agent_hub/features.json`); amends [ADR-080](080-test-runs-as-operations.md) and [ADR-1776](1776-placed-test-runs.md); extended by [ADR-4574](4574-a-session-brings-the-files-of-a-test-run-into-its-workspace.md), which brings the files into a workspace.

- [KONZEPT](../KONZEPT.md): [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: A `test.run` names files and folders of its workspace (`files`).
  The runner takes them out of the VM before it deletes it and keeps them, sealed with the task's key, on the device of the run's session for the time the hub names.
  A later `test.run` of the same task names earlier runs (`files_from`) and finds their files and a list of every named run in `/workspace/.test-runs`.

(Numbered after its pull request, `adr/README.md`.)

## The defect

`test.run` returned the state, the exit code, the log's size and the last 8192 characters.
A gate that needs the files of all parts of a split suite - the `combine` job with the coverage gate of `platform-runner.yml`, the `merge` job of `platform-web-e2e.yml` - could therefore not run in test VMs.

## Decision

1. **Files are named, never guessed.**
   `files` names 1 to 50 files or folders relative to `/workspace`.
   They are taken after the command whatever its outcome, also when the VM's lifetime ([ADR-1849](1849-a-test-or-ci-vm-lives-at-most-90-minutes.md)) ended it, within the window for the output.
2. **They stay with the runner device.**
   The hub stores no copy, also no sealed one (E-67, owner decision of 2026-12-12); of the result it keeps the counts.
   The paths named in `files` stay in the operation's stored parameters.
   No API route and no request of the hub carries a file, so nothing of this touches the limit of 100 ms (ADR-1191).
   One archive per run lies in `<runner home>/run-files`, sealed with the task's key, so the wipe of the task covers it.
3. **The transfer is the one that exists.**
   Out of the VM: the pack of the workspace mirror, with a helper command of its own (`collect`), because `pack` leaves out what Git ignores and coverage files are ignored files.
   Into the later VM: the files are merged into the exported workspace, so they take its path, also to another device.
   From the target of a placed run to its source: sealed parts on the result's stream.
4. **Nothing is passed over.**
   A named path with nothing there is in `missing`, and so is every link, special file and unusable name in a named folder; a run whose files are not there is in `runs.json` and in the result with `present` false.
   Every run that named files gets an archive, also an empty one with its reason.
   Beyond a limit no file is taken, so a part never looks whole while it is not.
   The files never decide the run's state: when they do not arrive, the result of the command stands.
5. **The VM is not trusted.**
   Its helper follows no link and leaves the workspace nowhere; the runner refuses a file nobody named, counts again and hashes the files itself.
6. **The hub owns the limits** (E-76): 2000 files and 256 MiB of one run, 2 GiB of one task and 16 GiB of all tasks on a device, 24 hours.
   A runner without them refuses such a run before any VM.
7. **One definition for CI and tests later.**
   `agent_runner.workvm.resultfiles` knows nothing of test runs.
   Merging the CI VM and the test VM is not part of this decision.

## Rejected

- Files as sealed objects at the hub: any device could read them, but the owner decided that the hub keeps no copy of files.
- The artifacts of GitHub Actions: they need a workflow run and a GitHub token, and a test VM has neither.
- A warning instead of `missing`: the combining run could not decide on it.

## Activation, compatibility and rollback

- Activation: once every device of the environment runs a runner of this release and has built the work image with helper version 9 (#2561), one line of the switch for the environment.
- An older runner ignores the policy; an older hub names none, and the runner refuses the run.
  An older work image ends such a run `error` with the reason `start_failed` and a sentence that says so.
  An older guest gets the result without both fields (`guest_features.RUN_FILES`).
- Rollback: the switch off; kept files go at their time.

## Limits

- The files of a run are on the device of its session.
  A run of another session of the task on another device, or of the session after a move, does not find them and names the part as absent.
  This is an open gap against E-78 and E-92, by which one device or two makes no difference, and no exception from them.
  Until it is closed, the parts of one session are together whichever devices ran them, and an absent part is always named.
  A later pull request of the same task closes it: the archive goes sealed from device to device, on the stream that placed runs use, when a run names a run of another device.
- With a lifetime, the tail and the files share 60 seconds; files that do not fit are `not_collected`.
