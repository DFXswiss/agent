# ADR-3476: Review 1 comes first, then the light checks, then the heavy test runs

Status: Accepted (2026-12-27), on the owner's order of that day.
It amends [ADR-902](902-no-ci-before-review-1.md), [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-655](655-full-suite-after-review-1.md): a heavy run of a pull request waits for green light checks, not only for Review 1.
It amends [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), [ADR-2663](2663-one-row-per-heavy-test-run.md) and [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md): the heavy runs a pull request touches come after Review 1 and the light checks, no longer before Review 1.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) stage 1 in the same way, and [ADR-1478](1478-coordinator-light-checks-on-push.md) where it names the start of heavy suites.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), point 5 of its amendment of 2026-12-27: a start of the light checks by hand needs Review 1 as well.
It amends [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) point 23: the rows of the heavy runs and the repair of a red run come after a clean Review 1.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On every pull request Review 1 of the current head comes first, only without a defect do its light checks start, and only when all of them are green may a heavy run start.
  Nobody goes around that order by a start by hand.
  The rule stands in [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md#the-order) alone.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A session started the heavy test runs of a pull request first and entered their rows.
  Then it started both light checks with `gh workflow run`, and only after that it asked for Review 1.
- The texts allowed most of that.
  They asked for the touched runs and their rows before Review 1, and one named a start of the light checks by hand "without a review".
  No text said that a heavy run waits for the light checks.
- The owner's order, in the owner's words: «das ist vollständig falsch und muss zwingend verboten sein! die reihenfolge ist klar einzuhalten: review 1, nur wenn das mängelfrei darf der leichte ci lauf starten. nur wenn der leichte ci lauf vollständig grün, dann dürfen schwere tests starten / stelle sicher dass das als regel definiert ist»

## Decision

1. The order is Review 1, light checks, heavy runs, for every pull request of every repository that works by these rules.
   Its text stands in the topic `tests` of the session rules alone; every other text links to it.
2. A heavy run is what that topic calls one: a run of the list of test runs, however it is started, `due-tests.yml`, a heavy suite and a heavy check of `.agent/ci.json`.
3. A red, cancelled, missing or still running light check holds every heavy run.
   There is one exception, because the order would otherwise have no end: the light check fails while a touched heavy run has no renewed row that passed (`scripts/due_tests.py check`), and that row can only come from the run.
   So a light check that fails for this reason alone does not hold the runs it names.
   It stays red for Ready and the merge.
4. A start by hand is no way around the order, whoever gives it and by whichever means.
5. A new head starts again with Review 1.
   Review 1 is carried over in three cases, and in each the light checks must be green again at the new head before a heavy run starts:
   - the head only takes the base branch in, also with a conflict in nothing but CSV files ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md));
   - it changes only screenshot baselines that a visual review approved ([ADR-1525](1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md));
   - the hub recorded the carry in the working mode `coordinator` ([ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md)).
6. A commit that only enters rows is none of these cases, because it is a commit of the branch's own.
   Its head needs a new Review 1 and green light checks; the heavy runs do not run again for it.
7. The three kinds of pull request whose light checks start without a Review 1 stay as they are: a release pull request a bot opened, that of a measuring run ([ADR-2852](2852-the-hub-measures-develop-every-night.md)) and one no task leads (ADR-1921).
   A heavy run waits for green light checks there too.
8. Before Review 1 a session still checks its own files with lint, format, types and light tests, and measures single endpoints and pages.
   These are neither the light checks of the head nor a heavy run.

## Consequences

- A pull request that touches a heavy run gets Review 1 and the light checks twice: at the head with the change and at the head with the rows.
  All its heavy runs therefore run at one head, and their rows go into one commit.
- Review 2 is given at the head with the rows.
- A heavy run that fails for the change itself is repaired in a new head, which starts again with Review 1.
- This decision changes texts only.
  The hub holds the light checks for Review 1, but nothing refuses a `test.run` of a heavy run or a workflow started with a person's own access while the light checks are not green.
  Enforcing that is a change of its own.

## Alternatives considered

- **Rows before Review 1, as until now**: one head less, but the most expensive runs then test a change no one has reviewed.
- **No exception for the missing row**: no pull request that touches a heavy run could ever start it.
- **Report the missing row apart from the light checks**: the exception would end, but it changes the scripts and the workflow; it belongs to the change that enforces the order.
- **Carry Review 1 over a commit that only enters rows**: it needs a proof by the hub that no such rule has today.
