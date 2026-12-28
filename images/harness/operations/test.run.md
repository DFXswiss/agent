<!-- when: to run tests, lint or formatting checks in a fresh VM -->
- `test.run` – run tests, lint or formatting checks of a repository, private or public, in a fresh VM with a copy of
  your workspace.
  `cwd` is where the command starts, and `timeout_seconds` ends it (at most 5280).
  Its VM lives 90 minutes, start, transfer and setup included, so name fewer tests per run when one ends `timed_out`.
  Only the last part of the output comes back (`tail`); the complete output goes with the VM.
  Its test VM has exactly 1 core unless you name `cpus` (1, 2, 4, 8, 12 or 16, with 2 GiB RAM or more per core) or the
  script's `agent-resources` line names them: the platform never chooses more on its own and never rounds, so name the
  number the named tests need, and more only for tests that use them.
  The device your session runs on may be the only one the VM may start on, and it must have all its memory and disk free
  at once: 12 or 16 cores need an almost empty device, however quiet the other devices are.
  After a refusal or a `timeout` for want of room, order the next smaller size that does for the tests, with fewer tests
  per run when it is slower; never repeat the same size at once, since the refused run already waited its time.
  A credential comes only from an item of the agent vault (`vault`):
  `{"type": "test.run", "params": {"kind": "unit", "command": "cd repos/example-org/example-repo && npm ci && npx vitest run tests/example.test.ts"}}`
  `files` names result files the platform takes out of the VM before it goes, also after a red run, and keeps for a day;
  `files_from` puts those of earlier runs of this task into `/workspace/.test-runs/<run_id>/<path>` of a later one, for
  example to combine the coverage of several runs in a last one.
  Check `missing` and `reason` of the result's `files`, and `present` of each run in the result's `files_from` (in the
  VM: `/workspace/.test-runs/runs.json`): a part that is absent is named there, never left out.
  `model` gives the command model access of its own, for tests that call a model: `models`, each one your session's own
  access covers, and `max_tokens` for all tokens of the run together.
  It finds `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` in its environment, valid only while the run lasts and only
  for these models; what it uses is booked to your session.
  Name `max_tokens` with some room: it is checked before each request, and a request whose usage stays unknown uses up
  the rest of it.
