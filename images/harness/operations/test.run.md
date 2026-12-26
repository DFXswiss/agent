<!-- when: to run tests, lint or formatting checks in a fresh VM -->
- `test.run` – run tests, lint or formatting checks of a repository, private or public, in a fresh VM with a copy of your
  workspace (`kind` `lint`, `format`, `unit`, `integration`, `security` or `custom`; `cpus`, `cwd`, `timeout_seconds` up
  to 5280 and `vault` - items of the agent vault, as for `workvm_exec` below - optional).
  5280 seconds is the work time of the run's VM, which lives 90 minutes from its start, the last 2 minutes kept for the
  output and the deletion: a larger `timeout_seconds` is refused with `params_invalid` and a message that names the
  limit; name fewer tests per run then.
  The result has `state` (`passed`, `failed`, `error`, `timed_out`, `cancelled`), `exit_code`, `summary`, the last
  part of the output (`tail`) and its size for the user (the complete output goes with the run's VM); the answer may
  be `pending` first.
  While the platform's lifetime rule for test VMs is on, the result also names `lifetime`: the run's VM lives at most
  90 minutes from its start, so a run whose start, transfer and setup leave its job less time than it asked for ends
  `timed_out` with the reason `lifetime`.
  Its test VM has exactly 1 core unless you name `cpus` (1, 2, 4, 8, 12 or 16, with 2 GiB RAM or more per core) or the
  script's `agent-resources` line names them: the platform never chooses more on its own and never rounds, so name the
  number the named tests need, and more only for tests that use them.
  Not every device class offers every one of these sizes: a number the class of the device does not offer is refused
  with `vm_size_invalid`, one above what the device physically has with `limit_exceeded` and the largest it gives, and
  one that is not free right now waits:
  `{"type": "test.run", "params": {"kind": "unit", "command": "cd repos/example-org/example-repo && npm ci && npx vitest run tests/example.test.ts"}}`
  Where the platform offers it, `files` (files or folders relative to `/workspace`) names result files the platform
  takes out of the test VM before it goes, also after a red run, and `files_from` (run IDs of the same task) puts those
  of earlier runs into `/workspace/.test-runs/<run_id>/<path>` of a later one: for example to
  combine the coverage of several runs in a last one.
  Check `missing` and `reason` of the result's `files`, and `present` of each run in the result's `files_from` (in the
  VM: `/workspace/.test-runs/runs.json`): a part that is absent is named there, never left out.
  The files are kept for a day on the device of your session; without the feature the request is `params_invalid`.
