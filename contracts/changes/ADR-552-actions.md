# ADR-552-actions – contract changes

ADR-027 section 3 (additive).
Decision: [ADR-552](../../docs/platform/adr/552-tests-of-public-repositories-run-on-github-actions.md)
(the tests of a public repository run only on GitHub Actions; sessions read the logs of failed jobs and re-run runs
through the platform).

## Operation `github.get_job_logs` (`ops/`)
New type `github.get_job_logs` (class `read`, no dedupe): parameters `repo`, `run_id`, `ref`, `number`, `job`,
`github_identity` (exactly one of `run_id`, `ref`, `number`, a rule of the runner); result `{head_sha, runs:
[actions_run], jobs: [actions_job], truncated}`; new `$defs` `params_github_get_job_logs`, `result_github_get_job_logs`,
`actions_run`, `actions_job`.

## Operation `github.rerun` (`ops/`)
New type `github.rerun` (class `write`): parameters `repo`, `run_id`, `failed_only`, `github_identity`; result `{run_id,
run_attempt, failed_only, html_url}`; new `$defs` `params_github_rerun`, `result_github_rerun`.
Dedupe fields `repo`,
`run_id`, `run_attempt` (read by the pre-check), `jobs` (`failed` or `all`), 24 h (`ops/dedupe-fields.json`); dedupe
vectors in `vectors/dedupe.json`.

Both types join `ops/classes.json`, the `result` union of `ops/objects.json` and `events/objects.json`
`body_operation_params`.
No new error code: a run of another task's pull request, or one that has not finished, is
`rights_denied` with its sentence.

## Guest
The guest change `ADR-552-actions` (`src/agent_guest/contract_changes/ADR-552-actions.json`, ADR-491): the bundled
`ops/objects.json` gains both types; an older guest refuses them locally (`unknown_type`), as with `github.list_commits`
of FIX-03, so the runner needs no gate for them.
