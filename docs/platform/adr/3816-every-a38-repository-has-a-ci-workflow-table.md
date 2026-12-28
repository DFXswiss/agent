# ADR-3816: Every A38 repository has a CI workflow table

Status: Accepted (2026-12-28), on the owner's order of that day.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: The file `docs/ci-workflows.md` is a minimum requirement of the A38 quality rules (rule 8 in `docs/a38.md`).
  It is one table that names, for every workflow file and platform check, what starts it by itself on each long-lived branch and its mean measured runtime.
  In this repository `tests/platform/test_ci_workflows.py` compares the table with the workflow files; in every other repository the reviews judge it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner's order of 2026-12-28, in the owner's words: «diese sache im agent repo anwenden» and «sicherstellen dass diese datei (…) in jedem A38 Repo zwingend verlangt wird als A38 Regel», with «mit allem was dazugehört» and «mach es vollständig korrekt».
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
