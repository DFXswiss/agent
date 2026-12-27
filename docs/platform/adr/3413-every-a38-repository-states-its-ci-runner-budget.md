# ADR-3413: Every A38 repository states its CI runner budget

Status: Accepted (2026-12-27).

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: The file `docs/ci-runner-budget.md` is a minimum requirement of the A38 quality rules (rule 7 in `docs/a38.md`).
  It names the budget and, per event, the measured runner seconds of every automatic job and their sum, each figure with its run or marked as an estimate.
  In this repository `tests/platform/test_ci_budget.py` compares the file with the figures it sums, so there is one truth.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The budget of 10 runner-minutes per push or pull request update holds for every repository that adopts A38, but no rule asked a repository to say what its automatic checks take.
- Several adopters have the file `docs/ci-runner-budget.md` already, others have none, so a review in those cannot tell whether a new automatic job still fits the budget.
- This repository had its figures in two places: the constants of `tests/platform/test_ci_budget.py` and sentences of `CONTRIBUTING.md`, which no test compared with them.

## Decision

1. The owner's order makes the file a minimum requirement of the A38 quality rules.
   It stands as rule 7 in `docs/a38.md`, section "Pull request quality rules", so that both reviews judge it in every adopting repository.
2. The file lies on the integration branch and names at least the budget and, for each push to a long-lived branch and for the update of a pull request, the measured runner seconds of every automatic job and their sum.
   Each figure names the run that measured it, or is marked as an estimate with its basis.
3. A pull request that changes which automatic jobs an event starts, or their measured figures, updates the file in the same pull request.
4. A repository without the file has an open deviation.
   The deviation is no finding of a pull request that changes none of the automatic jobs, so the requirement holds up no unrelated work.
   The classes of finding stay as they are: a missing update is a merge blocker only with one harm of the closed list of `REVIEW.md`.
5. In this repository the constants of `tests/platform/test_ci_budget.py` stay what the test sums, and the file shows them.
   The test reads the tables of the file and fails when the file is missing, when a figure or a run differs and when a job is missing or too many.
   `CONTRIBUTING.md` keeps the rules and points to the file for the figures.

## Consequences

- A change of a figure touches the test and the file; the red light check names the table that differs.
- The adopters that lack the file each need a pull request of their own.
- The platform does not check another repository's file by a program: the reviews judge it.

## Alternatives considered

- Generating the file from the test: the file would need a generator and a check that it ran, while a comparison alone catches every difference.
- Reading the figures from the file in the test: a Markdown table would then be the source of a gate, and a reader's edit would change what the gate sums.
- Only a sentence in "Start and budget of the checks": the reviews check the numbered quality rules, so a requirement outside them would be judged by nobody.
- A field in `.github/a38.json`: every repository on an older pin of the schema would refuse it, and it could not hold the basis of an estimate readably.
