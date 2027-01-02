# ADR-3816: Every A38 repository has a CI workflow table

Status: Accepted (2026-12-28), on the owner's order of that day.
Corrected on 2026-12-28 ([Correction](#correction-2026-12-28-the-order-by-its-content-and-the-adopters-that-have-the-table)): the context gives the order by its content, seven adopters have the table already, and each of them holds it by a test of its own.
Changed on 2027-01-02 ([Amendment](#amendment-2027-01-02-the-time-per-branch-a-total-and-two-limits)): the cells hold times instead of starts, the last row is a total, and two limits hold.
The amendment replaces points 2 to 5 of the decision.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: The file `docs/ci-workflows.md` is a minimum requirement of the A38 quality rules (rule 8 in `docs/a38.md`).
  It is one table with the mean time of a run of every workflow on a pull request and on each long-lived branch, and a total per column.
  No run takes longer than 3 minutes and no total more than 10; only the jobs that carry out a deployment are exempt.
  One script checks the table against the workflow files in the light check of each repository, and the reviews judge the rule.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner's order of 2026-12-28 has two parts: this repository gets the CI workflow table with everything that belongs to it, complete and correct, and an A38 rule makes the file mandatory in every repository that adopts A38.
  The file it names is `docs/ci-workflows.md` of the private API repository; its address is left out here, because this repository names no private repository.
- That repository and this one have the table already, but no rule asked any repository for it.
- [ADR-3413](3413-every-a38-repository-states-its-ci-runner-budget.md) made `docs/ci-runner-budget.md` a requirement.
  That file says what the automatic jobs of an event cost; it does not list the workflows that start only by hand, nor show per branch what starts each workflow.

## Decision

1. The file `docs/ci-workflows.md` is a minimum requirement of the A38 quality rules.
   It stands as rule 8 in `docs/a38.md`, section "Pull request quality rules", so that both reviews judge it in every adopting repository.
2. The file lies on the integration branch and is one table and nothing else.
   Its columns are the workflow, each long-lived branch and the mean measured runtime.
3. Every workflow file is linked in exactly one row, and so is every platform check of `.agent/ci.json` where the repository has one.
   A row may link several workflow files only when all its other cells hold for each of them, as both existing tables do for their cancellers.
4. The cell of a branch names every automatic start there that does work, or is `—`.
5. A runtime is a measurement whose runs the repository records, or `—`, never an estimate.
   In this it is stricter than the runner budget, which allows an estimate with its basis because its sums need a figure for every job.
6. A pull request that adds, removes or renames a workflow or a platform check, or changes what starts one, updates the file in the same pull request.
   A new measurement alone is no duty of a pull request.
7. A repository without the file, or with a file that lacks one of these points, has an open deviation.
   The deviation is no finding of a pull request that changes none of the workflows and platform checks, so the requirement holds up no unrelated work.
   The classes of finding stay as they are: a missing update is a merge blocker only with one harm of the closed list of `REVIEW.md`.

## Enforcement

- In every adopting repository Review 1 and Review 2 judge the rule, exactly as they judge rule 7.
  Neither the guard, nor `agent a38`, nor the approval gate reads either file of another repository.
- In this repository `tests/platform/test_ci_workflows.py`, a light check, fails when a workflow file or a platform check has no row or two, when a cell of a branch contradicts the workflow files and when a runtime is not the mean of the recorded runs.
- `tests/test_a38_adopter_docs.py` fails when the rule, or one of the texts that list what an adopter keeps or what a review checks, no longer names the file.

## Consequences

- The adopters that lack the file each need a pull request of their own.
- The runtimes of this repository's table show `—` until a new measurement is recorded, because no operation of the platform reads the runs of GitHub Actions today.
  That meets the rule: `—` says that no measurement is recorded.

## Alternatives considered

- Widening rule 7 to both files: the two answer different questions, allow different figures and change for different reasons, so one rule for both would be read wrongly for one of them.
- One row per workflow file without exception: both existing tables would have to repeat rows that differ in nothing but the link.
- An estimate where no run is measured: a reader could not tell it from a measurement in a table that holds nothing but the figure.
- A check of the other repositories' files by the guard or the approval gate: rule 7 has none, and what starts a workflow follows from each repository's own gates and settings, which a central program does not know.

## Correction 2026-12-28: the order by its content and the adopters that have the table

- The first point of the context quoted the order word for word in German.
  An ADR is written in English, so that line now gives the content of the order in English; nothing of the decision changes with it.
- The second point of the context names two repositories with the table, which is wrong.
  Seven adopters have `docs/ci-workflows.md` with a test of their own: this repository, the private API repository, `DFXswiss/app`, `DFXswiss/docs`, `DFXswiss/front-api`, `DFXswiss/wallet-api` and `DFXswiss/packages`.
  Ten other adopters have no such file, counted over the repositories of the organizations; these are the ones the first point of the consequences means.
- The summary says that in every other repository the reviews judge the table, which is incomplete.
  A repository that has the table holds it by its own test, which compares the table with that repository's workflow files.
  The A38 rule itself, that every adopter has the file and that it meets rule 8, is enforced across the repositories by Review 1 and Review 2, as the section "Enforcement" says.
- Rule 8 in `docs/a38.md` stays as it is: it asks every adopter for the file and names no number of repositories that have it.

## Amendment 2027-01-02: the time per branch, a total and two limits

The owner decided the shape and the limits on that day, for every repository that adopts A38.

1. The columns are the workflow, the pull request and each long-lived branch.
   A cell holds the mean time of a run there, `–` where nothing starts by itself, or `not measured`.
   One mean for a whole row hid that the same workflow takes a different time on each branch.
2. The time of a run is from its creation to the end of its last job, as a person waits for it.
   The running time of the jobs alone leaves out the wait for a runner, which is most of a run of `platform-static`.
3. The workflows and platform checks that start nothing by themselves stand in one line below the table, so that every file is still named exactly once.
4. The last row is the total of each column.
   It carries `≥` while a cell above it is not measured, so an incomplete sum never reads as a complete one.
   It adds the exact means and is rounded up once, so it can be a little lower than the sum of the rounded cells.
5. No run takes longer than 3 minutes, and no total is more than 10 minutes.
6. Only the jobs that carry out a deployment are exempt: the build and publish of what is deployed, the rollout, and the release of an app to a store.
   Their time stands in round brackets and counts in neither limit.
   Checks and tests are never exempt, also beside a deployment in one workflow; release checks and the workflow that opens a release pull request are no deployment.
   The script judges each such job by its actions and commands and by its ID and name, never by the name of a step.
   A job with a check in it is a check as a whole, and a build is exempt when a job that deploys waits for it.
   Of a called workflow only the jobs that deploy are exempt, each named as `<calling job>/<job>`.
7. There is no other exemption, no deviation with a reason and no switch.
   A value over a limit is an open defect, repaired by making the run faster, never by dropping a test or hiding a workflow.
   It holds a pull request only when that pull request changes the workflow and makes it slower, so a repository over a limit is not blocked before its repair.
   A time the base did not measure proves nothing slower and is an open defect; a new workflow brings all of its time.
   The same holds for a total that is over the limit only with such a time.
8. `scripts/ci_workflow_table.py` makes the table from `docs/ci-workflow-runs.json`, renews the times from the newest 20 successful first attempts per cell, and checks both files.
   The start and end of each run are recorded, so every mean can be computed again.
9. The budget of 10 runner minutes ([ADR-3413](3413-every-a38-repository-states-its-ci-runner-budget.md)) stays beside these limits: it counts the seconds of every job on a runner, parallel ones each, and no wait.
10. The light check of every repository holds the table and its limits with that script.
    Here it runs with the guards of what a change touches (`scripts/light_consistency.py`).
    A pull request is red for an error of the table it brings itself; one its base already has is an open defect, and on a branch without a base every error is red.
    The test of the recorded starts in this repository holds to the same: it fails no change that touches none of the files it compares.
    A value over a limit counts as point 7 says.
    A workflow that certainly starts by itself has a cell there; a start that hangs on a job condition the script cannot read is left to the reviews.
    A workflow switched off on GitHub stands under `disabled` in the record, with the day that was read, because its file does not show it.
    Another repository adds one step to its existing light workflow, `DFXswiss/agent/.github/actions/ci-workflow-table` at a full commit SHA, so the rule has one implementation and no repository carries a copy.

What starts a workflow is no longer in the table.
In this repository `tests/platform/ci_workflows.py` still records the starts and compares them with the workflow files, and the test holds the filled cells of the table against them.

The first means of this repository were read on 2027-01-02 without their run IDs, and the record says so under `reading`.
No operation of the platform gives a session the start and end of a run, so the script runs where GitHub can be read; its first run replaces them all.
On that day `platform-pr-check` is over the limit of 3 minutes on a pull request, on `develop` and on `staging`.
