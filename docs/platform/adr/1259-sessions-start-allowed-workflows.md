# ADR-1259: Sessions start allowed workflows on their pull request's branch

Status: Accepted (2026-12-15)

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54)
- Deviates from DESIGN.md: no
- Summary: The new operation `github.workflow_dispatch` (class `write`) starts a GitHub Actions workflow on the head branch of an open pull request of the session's own task, only a workflow on the platform's allowlist of its repository, never one whose name holds deploy, release, prd, prod, production or publish, and never on develop, staging, main, master, a tag or a SHA.

(Numbered after its pull request, `adr/README.md`.)

## Context

Since [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md) a public repository's tests run only on GitHub's runners, and the platform refuses `test.run` for it.
Some artefacts of a pull request only a workflow of its repository produces: the visual baselines of `DFXswiss/app` (`.github/workflows/visual-update.yml`) and the Flutter goldens of `RealUnitCH/app` (`.github/workflows/golden-regenerate.yaml`).
A session had no way to start such a workflow: task 01a276e6 (`DFXswiss/app#2023`) needed new visual baselines, and the orchestrator dispatched run 49433518364 by hand.
`github.rerun` re-runs an existing run only, and a workflow with the trigger `workflow_dispatch` alone never has one.

This is a bug fix: the platform promised sessions the checks and artefacts of a public repository on GitHub, and one kind of them was out of reach.
It has no feature switch; which workflows a session may start is reviewed configuration.

## Decision

### 1. The operation

`github.workflow_dispatch` (class `write`, `contracts/changes/ADR-1259.md`, 03-api.md section 9) takes `repo`, `workflow` (the file name below `.github/workflows/`, no path), `ref` (a branch), optional `inputs` (at most 10 names, each with a text of at most 1000 characters) and optional `github_identity`.
It is built like `github.rerun` of ADR-552: the GitHub identity the task's GitHub operations resolve (KOR-47), the audit row of every operation, the write lane of the GitHub budget (ADR-1051), the App permissions `actions: write`, `contents: read` and `pull_requests: read` (ADR-681 section 2).

### 2. The formal rules (`agent_runner/github/dispatch_policy.py`)

They need no GitHub and run with the formal checks, before the pre-check reads anything; each refusal is `rights_denied` with its sentence:

1. `ref` is never `develop`, `staging`, `main` or `master` in any case (also with `refs/heads/`), never a full ref name such as `refs/tags/v1` and never a text that reads as a commit SHA (7 to 64 hex digits).
   A protected branch of the workgroup settings is `branch_protected`, as for a push.
2. The hard deny: a workflow whose file name holds `deploy`, `release`, `prd`, `prod`, `production` or `publish`, in any case, is never started, whatever the allowlist says.
3. The allowlist `ALLOWED`: the repository (owner/name in any case) and the workflow's file name (exactly) must be listed.
   Its first entries are `DFXswiss/app` with `visual-update.yml` and `RealUnitCH/app` with `golden-regenerate.yaml`.

The platform has no store of operation policies that an organization edits, so the allowlist is a constant of the runner, changed only by a reviewed pull request with its test (`docs/platform/runbooks/operator-github.md`, "Workflows sessions may start").

### 3. The pre-check (`agent_runner/github/dispatch.py`)

1. `ref` must be the head branch of an **open** pull request of the session's own task in `repo`: one its `github.create_pull_request` operations opened or found, on this device or registered at the hub (`results.task_pulls`, the mechanism of `github.rerun`).
   Each such pull request is read at GitHub: state `open`, head repository the repository itself (a fork's branch never matches, nor a deleted fork's `null`) and head branch exactly `ref`.
   Another task's pull request, a closed one, a fork's branch and a branch without a pull request are refused alike.
   The pull request's head commit is the dispatch's `head_sha`.
2. The workflow file must exist on that commit (`not_found` otherwise) and name the trigger `workflow_dispatch` outside a comment (`rights_denied` otherwise).
3. The workflow file on that commit must be the same blob as the file of the same path on the repository's default branch (`default_branch` of `GET /repos/{r}`; GitHub's blob SHA of both), else `rights_denied`:
   a file the default branch does not have is refused with "The workflow file does not exist on <default branch>; a person dispatches a new workflow.",
   another blob with "The workflow file on the branch differs from the one on <default branch>; a person dispatches a changed workflow."
   The pull request's base never counts: it may be another feature branch that changed the workflow, and a pull request stacked on it would pass a comparison with its base (decision of the coordinator, 2026-12-15, after Review 1).
   Decision of the coordinator (2026-12-15): the allowlist names a file, not its content, so without this check a session could rewrite `visual-update.yml` on its own branch and run its own code with the repository's secrets.
   What the check protects is the workflow YAML: its steps, its permissions and the secrets it exposes are those the default branch holds after review.
   The dispatched workflows run the branch's own code by design (they build and test it to produce baselines and goldens), and that code can use what the default branch's YAML exposes to it.

The dedupe fields are `repo`, `workflow`, `ref`, `head_sha` and `inputs` for 10 minutes: the same workflow on the same head with the same inputs is started once in that window, a new head or other inputs start it again.
`inputs` is the SHA-256 (hex) of the body JSON of the inputs (sorted keys, no whitespace, UTF-8), of `{}` when they are left out.
Decision of the coordinator (2026-12-15): the inputs belong to the dedupe fields, because a dispatch with other inputs is another request, while an exact repetition stays a duplicate.

### 4. The dispatch and its run

A dispatch names a branch, and GitHub runs the branch's tip, while the pre-check read the workflow file at the head commit; a push in between (also during a wait for the GitHub quota before the executor runs) would run a file nobody checked.
The executor therefore holds the checked head (decision of the coordinator, 2026-12-15, after Review 1):

1. Right before the dispatch it reads the branch's tip (`GET /git/ref/heads/{ref}`); a tip other than the checked `head_sha`, or a branch that is gone, is `rights_denied` with "The branch moved after the check (its tip is no longer the head that was checked); ask again." and nothing is started.
2. It posts `POST /repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches` with `ref`, `inputs` and `return_run_details: true`.
3. When GitHub names the run, the executor reads it (`GET /actions/runs/{id}`); a run of another head (a push in the moment between steps 1 and 2), or one whose head cannot be read, is cancelled (`POST /actions/runs/{id}/cancel`, covered by `actions` write).
   The operation then fails `rights_denied` with a sentence that names the run; when the cancel fails too, the sentence names the run's URL to cancel it by hand.

GitHub answers the run's ID and URL since 2026-02-19; an answer without them (`204`) leaves `run_id` `null` with a `note` and the workflow's page as `html_url`.
Then only step 1 holds the head: a push in the short window between the read of the tip and the dispatch is not caught, which only an older GitHub Enterprise Server that answers `204` leaves open.
Decision of the coordinator (2026-12-15): no bounded search for the run after a `204`, because github.com names the run and only an older GitHub Enterprise Server answers `204`; there the session finds the run with `github.get_checks` on `head_sha`, as the note says.
GitHub's refusal of the dispatch (`403` that is no access refusal, `409`, `422`, for example an input the workflow does not declare) is `rights_denied`; an access refusal keeps its next step.
The result is `{run_id, html_url, workflow, ref, head_sha, note?}`.

The run's status and conclusion need no new type: `github.get_job_logs` with `run_id` returns the run with `status`, `conclusion`, `head_sha` and `html_url`, and `github.get_checks` with `head_sha` waits for the checks of the head.

### 5. Rights

The type has the class `write`, like `github.rerun`: the role `development` allows it, `read_only`, `review`, `merge`, `security` and the analysis do not.
The coordinating writes of an orchestrator session (ADR-1012 section 2) do not name it, and the hosted orchestrator (ADR-912) does not get it either.
Decision of the coordinator (2026-12-15), least privilege: a dispatch runs code, and an orchestrator does no work itself but captures tasks, so only the development role dispatches.

An agent-parity entry (`docs/platform/agent-parity.md`) is not needed: that list pairs web actions with agent-tool commands, and this is an operation of a session (decision of the coordinator, 2026-12-15).

## Consequences

- A session produces visual baselines and goldens on its own pull request's branch without a person; the workflow commits them as the repository's workflow does.
- A workflow that is not on the allowlist is refused with the sentence that a person adds it; the sessions' rules say the same.
- No deploy, release or production workflow and no run on a release branch can be started through the platform, also not by an allowlist entry added by mistake.
- A session runs an allowed workflow only as the repository's default branch holds its YAML: a pull request that changes an allowed workflow, or adds one - also through a branch it is stacked on - has it dispatched by a person until the change reaches the default branch.
- A run the platform reports as started ran on exactly the checked head (`head_sha` of the result): a branch that moved after the check is refused before the dispatch, and a run of another head is cancelled and the operation fails.
  On a GitHub that answers `204` the run is not read back, so only the refusal before the dispatch holds.
- The branch's own code runs in the dispatched workflow by design; the check keeps the workflow's steps, permissions and exposed secrets those of the default branch.
- An older guest refuses the type locally (`unknown_type`) until it bundles the contract change `ADR-1259-workflow-dispatch`, as with `github.rerun` of ADR-552.
