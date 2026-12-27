<!-- when: to start an allowed GitHub Actions workflow on the branch of a pull request of the task -->
- `github.workflow_dispatch` – start a GitHub Actions workflow on the head branch of an open pull request of this task,
  for an artefact only a workflow produces (visual baselines, goldens).
  Never start a light check or a heavy run with it to get ahead of their order (topic `tests`).
  The operation's contract lists the workflows per repository that may be started, never one that deploys, releases or
  publishes and never on a release or default branch; a refusal names its reason.
  A workflow your branch changed or added is started by a person, and a branch cut from a commit of a merged branch
  first merges the default branch.
  Push first, then ask: the run is held to the head the platform checked, so a push in between refuses it.
  Follow the run with `github.get_job_logs` (`run_id`) or `github.get_checks` (`head_sha`):
  `{"type": "github.workflow_dispatch", "params": {"repo": "DFXswiss/app", "workflow": "visual-update.yml", "ref": "fix-typo"}}`
