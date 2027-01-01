# ADR-4718: Every round of a pull request counts, and one that does not converge is shown and slowed down

Status: Proposed (2026-12-31).
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 3 (the rounds, the steps `observe` and `asked`), [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md) (a job ordered again from the third time on) and [ADR-076](076-situation-view-and-attention-categories.md) rule 6a (two more reasons).

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: While the hub leads a pull request, a head that replaces one whose review found defects counts a round, whoever pushed it, and a total per pull request survives the job `ask`.
  From ten rounds on the list of pull requests, the attention of the task and the audit name it, and the next Review 1 waits longer each time.
  A job that comes again without a result is named the same way from the third time on.
  It asks no person and never stops a pull request.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A round counted only with a job that fixes something.
  The job `review_1` tells the session to repair what its review finds and to push in the same job, so the usual new head came without such a job and counted nothing.
- The job `ask` that ends ten counted rounds started the count from zero with the next head.
- So a pull request that never converges ran paid reviews without a bound, each new cycle at once, and nothing in the web client, the attention or the audit told it from a healthy one.
- A job nobody finishes comes again without an end (ADR-3364), at most every two hours, and looked each time like a first one.

## Decision

1. While the hub leads, a head that replaces one whose Review 1 or Review 2 found defects counts one round, whoever pushed it.
   So does a head that replaces one whose job for migrations that do not fit the base a session got: that job counts no round itself, and a base that moves on can bring it again and again.
   A head whose own job counted a round already counts no second one, and neither does one whose newer review is clean.
   Such a round raises the total of point 2 alone.
   The rounds of the cycle, after which the job `ask` comes, count the machine's own jobs as before: a head that converged late still gets the job for its conflict, its red check or its rows.
2. The driver state keeps `total`, the rounds of the pull request over all its heads.
   It survives the job `ask`, after which the rounds of the cycle start from zero as before.
   A state stored earlier has the rounds it had.
   Another pull request, and one that is reopened, starts from zero.
3. From `ROUNDS` (10) rounds in all on a pull request counts as one that does not converge.
   That is the number of the machine's own jobs after which it gives the job `ask`: no job of the first cycle changes, and no second number has to be kept in step with it.
4. From then on the first Review 1 of each new head waits with the reason `rounds_pause`: 15, 30, 60 and then every time 120 minutes after the head came, the growing times of an unconfirmed job (ADR-3370).
   The state keeps when the head came (`arrived`), so a job withdrawn meanwhile does not begin the wait again; a state stored earlier has no such time and counts from the start of its step.
   Every job after that review follows from it, so this one wait slows the whole cycle.
   The job for migrations that do not fit the base comes in place of that review, so it waits the same time once ([ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 9); otherwise such a series would go on without a pause.
   A conflict waits for nothing.
   No number of rounds ends the work on a pull request.
5. A job the hub orders again because nobody worked on it is named from the third time on: two times are the normal way of a session that ended.
   Its times grow already (ADR-3364), so nothing else changes for it.
6. Both are shown with their count:
   - the list of the open pull requests carries `work.repeats` with `many_rounds` or `job_again` and the count, and the page of the open pull requests shows it;
   - an idle task has `done/pull_many_rounds` or `done/pull_job_again` in its attention, without the count, since an attention record holds a reason and a reference only;
   - the audit gets one row `task.mode_driver` with the reason and `count`, and one more each time the count grows.
7. A finished head converged: the step `done` names no rounds.

All of it holds only where the hub leads the pull requests of the workgroup; everywhere else the machine decides as before.
There is no feature switch of its own.

## Consequences

- A pull request with many rounds costs at most one cycle more every two hours, plus the time of the cycle itself.
- The driver state gets five fields, each left out while it says nothing; no table, column or migration changes.
- A page loaded before the deployment refuses the whole list for a step it does not know.
  So the hub sends `rounds_pause` as the step `unknown` with its word (`agent_hub.pulls.every.LATER_STEPS`): that page shows a step it does not know and leaves `repeats` out, and the present one reads the word as the step.

## Alternatives considered

- **Stop after a number of rounds**: a pull request that rests silently is what ADR-3364 ended.
- **Ask a person**: no job asks a person any more (ADR-2911).
- **Count each head, whatever its review said**: a head after a clean Review 1 that takes the base branch in, or a carried review, is no sign that the work does not converge.
- **Pause every job**: a conflict or a red check would wait as well, although their repair is what ends the rounds.
