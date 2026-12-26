<!-- when: to start an allowed GitHub Actions workflow on the branch of a pull request of the task -->
- `github.workflow_dispatch` – start a GitHub Actions workflow on the head branch of an open pull request of this task,
  for an artefact only a workflow produces (visual baselines, goldens), or for the light checks a Review 1 job of the
  working mode `coordinator` names (ADR-1478): `workflow` is the file name below `.github/workflows/`, `ref` the
  branch, `inputs` optional (at most 10 texts).
  The operation's contract holds the list of workflows per repository that may be started (today the visual baselines
  of DFXswiss/app and the goldens of RealUnitCH/app, and the light checks `platform-pr-check.yml` and
  `platform-static.yml` of DFXswiss/agent and `pr.yml` of DFXswiss/app, which the platform admits only for a task in
  the working mode `coordinator` while the switch `coordinator_light_on_push` is on, else `light_not_coordinated`),
  never one whose name holds deploy, release, prd, prod,
  production or publish, and never a dispatch on develop, staging, main or master, a `refs/`, `heads/`, `tags/` or
  `remotes/` name or a SHA: such a request is refused at once (`params_invalid`, the pointer names the field).
  It runs only while the workflow file on your branch is one the repository's default branch held: your branch did not
  change it since it left the default branch (a workflow your branch changed or added, also through a branch your pull
  request is stacked on, is dispatched by a person, and a branch cut from a commit of a merged branch first merges the
  default branch); that and every other refusal is `rights_denied` with the reason.
  Whether the branch belongs to a pull request of this task the platform decides from the pull requests registered
  for this task (opened with `github.create_pull_request` on any device, or linked by a person), not from your session.
  The run is held to the checked head: a push to the branch after the check refuses the dispatch, and a run GitHub
  started on another head is cancelled and the operation fails; push first, then ask again.
  The result names the run (`run_id`, `html_url`) and the head commit (`head_sha`); read its status and conclusion
  with `github.get_job_logs` (`run_id`) or `github.get_checks` (`head_sha`):
  `{"type": "github.workflow_dispatch", "params": {"repo": "DFXswiss/app", "workflow": "visual-update.yml", "ref": "fix-typo"}}`
