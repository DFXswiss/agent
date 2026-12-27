# ADR-3478: Review 1 comes first, then the light checks, then the heavy test runs

Status: Accepted (2026-12-27), on the owner's order of that day.
It amends [ADR-902](902-no-ci-before-review-1.md), [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-655](655-full-suite-after-review-1.md): a heavy run of a pull request waits for green light checks, not only for Review 1.
It amends [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), [ADR-2663](2663-one-row-per-heavy-test-run.md) and [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md): the heavy runs a pull request touches come after Review 1 and the light checks, no longer before Review 1.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) stage 1 in the same way, and [ADR-1478](1478-coordinator-light-checks-on-push.md) where it names the start of heavy suites.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), point 6 of its amendment of 2026-12-27: a start of the light checks by hand needs Review 1 as well.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 3: Review 2 waits for the light checks.
It amends [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) point 23: the rows of the heavy runs and the repair of a red run come after a clean Review 1.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On every pull request Review 1 of the current head comes first, only without a defect do its light checks start, and only when all of them are green may a heavy run start.
  Nobody goes around that order by a start by hand.
  The rule stands in [`images/harness/topics/run-order.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md) alone.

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
   Its text stands in the topic `run-order` of the session rules alone; every other text links to it.
   It is a topic of its own because every session reads it, also one that runs no tests and so does not get the topic `tests`.
2. A heavy run is what that topic calls one: a run of the list of test runs, however it is started, `due-tests.yml`, a heavy suite and a heavy check of `.agent/ci.json`.
3. A red, cancelled, missing or still running light check holds every heavy run, without an exception.
   So no light check of a pull request asks for the row of a heavy run.
   The whole chain is: Review 1, light checks fully green, heavy runs, their rows, the check of the rows.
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
9. The demand for the rows is a check of its own, the commit status `heavy test rows`, and no light check.
   - It is red while a heavy run the pull request touches has no renewed row that passed or is ignored ([ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md)), and while the change brings a run without a row or with a row that does not pass.
   - The part `platform tests` of `platform-pr-check` computes it with `scripts/list_checks.py --rows` and posts it, so it needs no runner of its own and none before Review 1.
     A red one leaves that part green; one that could not be judged or posted fails it, so green light checks always come with this status.
   - It holds every Ready and every merge through the hub.
     A Ready a session asks for is refused with `checks_not_green` while the status is red or pending, after Review 1 and before Review 2 is judged.
     No other check holds that Ready, as before.
     No rule file names it: GitHub shows it on the head and holds nobody's Ready or merge by hand on it, so whoever does either by hand reads it.
   - It stands in no list of the light checks: neither in `.github/pr-guard.json` nor in the lists of the release gate and of the gate that starts the light checks, and the hub judges the light state of a head without it.
     Once Review 1 has no defect, the light checks are green and only this status is not, the hub gives the job `fix_checks`, which says to start the runs, and orders neither Review 2 nor Ready for that head.
     A head without that Review 1 gets Review 1, or the fix of its findings, first.
   - What an edit cures, such as a test in no run or a row without a run, stays part of the light checks, and so do the measured response times, which come before Review 1.
10. Review 2 waits for the light checks in the working mode `coordinator` too ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
    After a clean Review 1 the hub orders no Review 2 while the light checks run, have not started or cannot be read, at most `CHECKS_WAIT`; a red one gives the fix first.
    Three heads do not wait, because nothing would end the wait: that of a fork whose light checks nobody started, one whose checks are held without a red or running one, and, by review comments, a draft whose label `ci` comes only with the job of Review 2.
11. The light checks of a push to `develop`, `staging` and `main` read the rows as before.
    No Review 1 and no heavy run of a pull request waits for them.

## Consequences

- A pull request that touches a heavy run gets Review 1 and the light checks twice: at the head with the change and at the head with the rows.
  All its heavy runs therefore run at one head, and their rows go into one commit.
- Review 2 is given at the head with the rows; one the hub ordered before a light check ran again or a row was missing keeps its job.
- A heavy run that fails for the change itself is repaired in a new head, which starts again with Review 1.
- The head with the rows is a new head: by point 6 it needs a new Review 1 and green light checks, and its `heavy test rows` turns green with them.
- A branch whose workflow file is older than this decision still has the rows inside its light checks and posts no `heavy test rows`; it takes `develop` in once.
  A missing status holds nothing by itself.
- Nothing refuses a `test.run` of a heavy run or a workflow started with a person's own access while the light checks are not green.
  Enforcing that is a change of its own.
- The hub does not check who posted `heavy test rows`.
  GitHub's combined status, which it reads, names no creator, and a creator would prove little: the workflow file and the script that compute the status are those of the branch.
  So whoever may write to the branch or post commit statuses can turn it green, as with the statuses of the light checks; a review sees a change of the script, and the release reads the rows themselves (ADR-2559).

## Alternatives considered

- **Rows before Review 1, as until now**: one head less, but the most expensive runs then test a change no one has reviewed.
- **An exception for a light check that is red only for a missing row**: the owner did not accept it, since each session would then decide which red counts and "fully green" would hold no more.
- **A workflow or job of its own for the rows**: it needs another runner and another start, and a red job of `platform-pr-check` would make that light workflow red.
- **Carry Review 1 over a commit that only enters rows**: it needs a proof by the hub that no such rule has today.
