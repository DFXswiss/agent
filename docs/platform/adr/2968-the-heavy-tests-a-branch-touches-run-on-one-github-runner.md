# ADR-2968: The heavy tests a branch touches run on one GitHub runner, started by hand

Status: Accepted (2026-12-26), decision of the owner of that day.
It amends point 2 of [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md) and the start of a run by [ADR-2663](2663-one-row-per-heavy-test-run.md): beside `test.run`, a workflow starts single heavy test runs.
Its point 1 is amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): on a pull request the workflow starts only after a Review 1 without a defect and once every light check of the head is green.
Its points 1 and 6 are amended by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): the workflow refuses every ref that is not the head branch of an open pull request of this repository, and reads that with `pull-requests: read`.
Superseded by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): the workflow `due-tests.yml` is removed; `scripts/due_tests.py run` starts the runs a branch touches in a test VM.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: `due-tests.yml` runs exactly the heavy test runs a branch touches, or the ones a person names, one after the other on one GitHub-hosted runner.
  Only a person starts it, or an agent on a person's order, and on a pull request only after Review 1 and the light checks.
  It prints the lines for `scripts/due_tests.py enter`; the author commits the rows.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A pull request has to renew the row of every heavy test run it touches (["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md)).
- Until this decision that worked only in a test VM of the platform, and the rule said "never on a GitHub runner".
  While the platform gives no test VM, no pull request can renew its rows, not even the one that repairs the platform.
- The workflows of the heavy suites run a whole suite, which the rule forbids for a pull request.
  No workflow called `scripts/due_tests.py run`, the one command that starts a single run.

## Decision

1. `.github/workflows/due-tests.yml` starts only by `workflow_dispatch`, on the head branch of an open pull request ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md)).
   A person starts it, or an agent on a person's order; no pull request event, label, comment, push or schedule does, so [ADR-902](902-no-ci-before-review-1.md) stays as it is.
   On a pull request it starts after a Review 1 without a defect and green light checks of the head ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
2. `scripts/due_tests.py select` names the runs: those the change since `origin/develop` touches, renewed or not, or those of the input `runs`.
   The names in the input are separated by `;`, because a name may hold a comma.
   A name that is no run fails the workflow before anything is prepared.
3. One job on one runner starts them in turn with `scripts/due_tests.py run`, in the group `heavy-runner-<branch>` of the heavy suites, so a branch still has at most one heavy run at a time.
4. The job prepares what the workflows of the suites of these runs prepare.
   The Python packages of all suites are installed together; databases, browsers, system packages and npm packages only for the suites that need them.
5. A run that failed, or whose `needs` are missing, is named in the job summary with its reason and stops no other run; the job is red then.
6. The lines of the runs stand in the job summary, in the log and in the artifact `due-tests`, also after a red run, a cancelled one or the time limit.
   The workflow commits nothing and holds only `contents: read` and `pull-requests: read`.
7. It posts no commit status, unlike the heavy suites of [ADR-2111](2111-dispatched-runs-report-a-commit-status.md).
   What counts is the row in `docs/platform/test-results.csv`, which the check `heavy test rows` judges; a status would hold the head a second time for the same fact.
8. A newer start on the same branch cancels the older one, as for the heavy suites.
   A newer commit does not: a line is bound to the test files and commands of its run, and `enter` refuses it when they changed.
9. It is no suite: `tests/platform/heavy-suites.json` stays as it is, and `heavy-results.yml` does not call it.

## Consequences

- The author has two ways to renew a row, with the same command, the same line and the same check.
- The runs share one machine, one environment and one database server, unlike the jobs of the suites; a run that only fails there is looked at like any other red run.
- GitHub ends a hosted job after 360 minutes; the runs get 330 of them.
  What did not finish has no line and is started again by its name.
- The check run of a red or cancelled run stays on the commit it ran on; the commit with the rows is a new head without it.
  That head keeps its reviews, since a CSV file is no change, and needs only the light checks again ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
- GitHub offers the start only once the file is on the default branch, and runs the file of the branch it is started on.
  So a branch created before this decision takes `develop` once first.
- The operation `github.workflow_dispatch` of the platform does not allow this workflow ([ADR-1259](1259-sessions-start-allowed-workflows.md)); a session there keeps `test.run`, and a person starts the workflow.

## Alternatives considered

- **An input that selects runs in each workflow of a suite**: six workflows with two meanings each, and a pull request that touches three suites needs three starts.
- **One job per run**: each needs its own preparation of several minutes, and the group lets only one work at a time anyway.
- **The workflow commits the rows**: it would need a write right beside the unreviewed code of the branch, and its commit would not be signed by the author.
