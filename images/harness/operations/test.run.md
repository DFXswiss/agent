<!-- when: to run tests, lint or formatting checks in a fresh VM -->
- `test.run` – run tests, lint or formatting checks of a repository, private or public, in a fresh VM with a copy of
  your workspace.
  `cwd` is where the command starts, and `timeout_seconds` ends it (at most 5280).
  Its VM lives 90 minutes, start, transfer and setup included, so name fewer tests per run when one ends `timed_out`.
  Only the last part of the output comes back (`tail`); the complete output goes with the VM.
  Its test VM has exactly 1 core unless you name `cpus` (1, 2, 4, 8, 12 or 16, with 2 GiB RAM or more per core) or the
  script's `agent-resources` line names them: the platform never chooses more on its own and never rounds, so name the
  number the named tests need, and more only for tests that use them.
  The VM may be bound to your session's device; then its memory (24 GiB for 12 cores) must be free there, whatever room
  other devices have.
  After a refusal or a `timeout` for want of memory, order the next smaller size that is enough for the tests, with
  fewer tests per run when it is slower; for want of disk a smaller size hardly helps.
  Ask for the same size only later, never at once.
  A credential comes only from an item of the agent vault (`vault`):
  `{"type": "test.run", "params": {"kind": "unit", "command": "cd repos/example-org/example-repo && npm ci && npx vitest run tests/example.test.ts"}}`
  `files` names result files the platform takes out of the VM before it goes, also after a red run, and keeps for a day;
  `files_from` puts those of earlier runs of this task into `/workspace/.test-runs/<run_id>/<path>` of a later one, for
  example to combine the coverage of several runs in a last one.
  To read or commit them yourself, bring a folder of them into your workspace with `workvm_sync`:
  `{"direction": "from_run", "run_id": "tr-0123456789ab", "path": "repos/example-org/example-repo/baselines"}`.
  Check `missing` and `reason` of the result's `files`, and `present` of each run in the result's `files_from` (in the
  VM: `/workspace/.test-runs/runs.json`): a part that is absent is named there, never left out.
  `model` gives the command model access of its own, for tests that call a model: `models`, each one your session's own
  access covers, and `max_tokens` for all tokens of the run together.
  It finds `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` in its environment, valid only while the run lasts and only
  for these models; what it uses is booked to your session.
  Name `max_tokens` with some room: it is checked before each request, and a request whose usage stays unknown uses up
  the rest of it.
