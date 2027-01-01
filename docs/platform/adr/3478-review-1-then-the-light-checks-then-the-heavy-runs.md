# ADR-3478: Review 1 comes first, then the light checks, then the heavy test runs

Status: Accepted (2026-12-27), on the owner's order of that day.
It amends [ADR-902](902-no-ci-before-review-1.md), [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-655](655-full-suite-after-review-1.md): a heavy run of a pull request waits for green light checks, not only for Review 1.
It amends [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), [ADR-2663](2663-one-row-per-heavy-test-run.md) and [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md): the heavy runs a pull request touches come after Review 1 and the light checks, no longer before Review 1.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) stage 1 in the same way, and [ADR-1478](1478-coordinator-light-checks-on-push.md) where it names the start of heavy suites.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), point 6 of its amendment of 2026-12-27: a start of the light checks by hand needs Review 1 as well.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 3: Review 2 waits for the light checks.
It amends [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) point 23: the rows of the heavy runs and the repair of a red run come after a clean Review 1.
Amended on 2026-12-28 by the owner's words quoted in point 6: a commit that changes nothing but CSV files keeps Review 1 and Review 2, and so does a conflict in nothing but Markdown and CSV files (points 5 and 6).
The same day the check of the rows is read from the run that judged them and holds as long as it has no result (points 9 and 10).
Amended on 2026-12-28 once more: which repository owes that verdict is a setting of the organization, and no stale or partial read answers green ([amendment](#amendment-of-2026-12-28-the-obligation-is-a-setting)).
Amended on 2026-12-28 on the owner's order: `heavy test rows` has a result only once every heavy run the pull request owes has its row, and no commit status before ([amendment](#amendment-of-2026-12-28-an-open-run-has-no-result)).
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md): the merge rule of a repository also holds `verified_rows`.
Amended by [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) (2026-12-30): an admin's explicit, audited start passes over the missing Review 1 for the checks it orders, and changes nothing else of the order.
Amended on 2026-12-30, after both reviews of #4351: the job for the rows stands only while the head waits for these rows alone, an empty answer of GitHub proves no other app, and whoever merges by hand reads the annotation of the latest job, also with a green status (point 9).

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
2. A heavy run is what that topic calls one: a run of the list of test runs, however it is started, a heavy suite and a heavy check of `.agent/ci.json`.
   No workflow runs one any more ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md)).
3. A red, cancelled, missing or still running light check holds every heavy run, without an exception.
   So no light check of a pull request asks for the row of a heavy run.
   The whole chain is: Review 1, light checks fully green, heavy runs, their rows, the check of the rows.
4. A start by hand is no way around the order, whoever gives it and by whichever means.
5. A new head starts again with Review 1.
   Review 1 is carried over in four cases, and in each the light checks must be green again at the new head before a heavy run starts:
   - the head only takes the base branch in, also with a conflict in nothing but Markdown and CSV files ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md));
   - its own commits since the reviewed head change nothing but CSV files (point 6);
   - it changes only screenshot baselines that a visual review approved ([ADR-1525](1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md));
   - the hub recorded the carry in the working mode `coordinator` ([ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md)), since 2026-12-31 only while the review comments decide.
6. A commit that only enters rows is the second of these cases, in the owner's words: «messzeilen sind csv dateien, csv datein zählen nicht als änderung. auch bei merge conflicts in md oder csv dateien zählt es nicht als ändeurng und darf nicht nochmals review 1 verlangen»
   Its head needs the light checks again, the reviews are carried; the heavy runs do not run again for it.
7. The three kinds of pull request whose light checks start without a Review 1 stay as they are: a release pull request a bot opened, that of a measuring run ([ADR-2852](2852-the-hub-measures-develop-every-night.md)) and one no task leads (ADR-1921).
   A heavy run waits for green light checks there too.
8. Before Review 1 a session still checks its own files with lint, format, types and light tests, and measures single endpoints and pages.
   These are neither the light checks of the head nor a heavy run.
9. The demand for the rows is a check of its own, `heavy test rows`, and no light check.
   - The pull request owes a renewed row that passed or is ignored ([ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md)) of every heavy run it touches or brings.
     The check has a result only once each of these runs has its row: green when all passed or are ignored, red when one failed and is not ignored or an entry is not valid.
     While a run has no row, the check is open: it has no commit status, neither red nor pending, and holds like a check without a result.
   - The part `platform tests` of `platform-pr-check` computes it with `scripts/list_checks.py --rows`, names the result in an annotation of its job and hands it to the job `check`, which posts a final one as a commit status; so it needs no runner of its own and none before Review 1.
     An open or a red one leaves both jobs green.
     One that could not be judged fails the part and so `check`, and one that the script did not write or that could not be posted fails `check`, so green light checks always come with an answer.
     The level of the annotation is that answer: a notice is green, a warning open and names every open run, an error red.
   - The hub reads the result from that annotation and never from the commit status, which only shows it (`agent_hub.automerge.heavyrows`).
     A status names no run and no creator, so whoever may post one could turn it green; a check run and its annotations belong to one workflow run at exactly one commit.
     The hub takes them only from the job `platform tests` that started last among the runs of `platform-pr-check.yml` at the head it judges, once all of them ended.
     A run of GitHub's merge commit is none of these.
     GitHub answers the jobs and the runs one after the other, so one list can lack what the other names.
     With more than one run, a run in a later attempt than its first, or a run whose job the first list lacks, the hub asks for all attempts once more.
     It believes that list only when it holds every job it saw before and, for every run that worked, the job of exactly that run's latest attempt; else nobody has judged the head.
     A check run names no attempt, so the hub reads the jobs of that attempt from GitHub (`GET /repos/{repo}/actions/runs/{run_id}/attempts/{n}/jobs`), and the newest job of the run in the list has to be the one named there.
     A green job of an earlier attempt therefore never speaks for a later one that no list shows yet.
     A latest attempt that ended without the job, such as one cancelled before, proves nothing: what the run judged before counts against a green verdict of another run and never for one.
     That holds whatever the run's conclusion, as long as GitHub's list of that attempt names other jobs and not this one, so a new green run ends it.
     An empty list of an attempt that failed, passed or ran out of time proves nothing, because such an attempt always has jobs, and the head counts as not judged.
     A job of that name that names another app than GitHub Actions says nothing about the rows.
     Any other one whose check suite belongs to no run the hub read is looked up by its suite: one of another workflow or another pull request says nothing about the rows, and one of the light workflow holds the head.
     No run at all holds it as well: a job of GitHub Actions always belongs to a workflow run, so an empty answer means that GitHub's list is behind and never that the job is another app's.
     A re-run of only the failed jobs lists a job that passed as a copy that can lack its annotations.
     Once the copy is proven to be the job of the latest attempt, the hub reads them from the original: the same job, with the same start, in an earlier attempt of the same workflow run.
     An annotation of a level other than notice, warning and error is no verdict, so nobody has judged the head and no job for runs follows.
     Such a copy has the highest ID but did not run last, so it never overrules what another run said later.
     GitHub does not document that a copy keeps the start: a green job with an earlier attempt that started at another time does not count while another run since that attempt was red or does not read.
     The same holds for two jobs that started in the same second: their order is not known, so a green one counts only when the other is green too.
     Of several green jobs of the other run with the same start, the latest one speaks by its own annotation, and an earlier one only where the later names no verdict, as a copy does.
     Where the order stays uncertain, a new run of `platform-pr-check.yml` at the head ends it.
     Another re-run of the same run does not, because its job may again be a copy.
     A session cannot start that workflow: the hub refuses it such a dispatch (`agent_hub.operations.dispatch`, `light_not_coordinated`) while the switch `coordinator_light_on_push` is off, as it is in every environment.
     It brings the base in with a clean merge when the base has moved, which keeps Review 1, and the hub starts the workflow at the new head.
     Otherwise a person with write access starts it on GitHub (Actions, `platform-pr-check`, "Run workflow" at the branch), and enters the full SHA of the head in the input `head`, which the form requires.
     The other way, to compute the result again in the hub, needs the history of the branch, which the hub does not keep, and would be a second copy of the rule.
   - No result is no proof that nothing is missing, and neither is a missing commit status.
     While the job has not ended or its result cannot be read, the head is not judged: the hub sets no Ready, refuses one a session asks for, orders no Review 2, gives no job for the rows and merges nothing.
     The kept facts of a head name the state of its rows in every case; facts without it, from a build of an earlier release, decide nothing and are built anew at once.
     The name of that fact carries the version of the judgement (`heavy_rows_v2`), so the facts of a build that did not prove the latest attempt yet decide nothing either.
     A release pull request, a head of a fork at which the light workflow never ran, a repository without the setting `verified_rows` and a branch whose workflow file does not have the check yet owe no result.
     A commit status `heavy test rows` still counts there as it stands.
     `DFXswiss/front-api` posts one and names no annotation, so the hub cannot verify it before that repository names its result in one too.
   - It holds every Ready and every merge through the hub.
     A Ready a session asks for is refused with `checks_not_green` while the check is red, open or without a result, after Review 1 and before Review 2 is judged.
     No other check holds that Ready, as before.
     No rule file names it: GitHub shows a final result on the head and holds nobody's Ready or merge by hand on it.
     Whoever does either by hand reads the annotation of the latest `platform tests` job at the head, also with a green status, and acts only when that job has ended and its annotation is green.
     The status alone proves nothing: it may be missing, and it may be of an earlier run at the same commit.
   - It stands in no list of the light checks: neither in `.github/pr-guard.json` nor in the lists of the release gate and of the gate that starts the light checks, and the hub judges the light state of a head without it.
     Once Review 1 has no defect, the light checks are green and only this check is open or red, the hub gives one job `fix_checks` for it per head, also at a head that had one for a failed light check before, which says to start the runs and to correct an `ignored_until` that may not stand there without a run, and orders neither Review 2 nor Ready for that head.
     One job is not one delivery: while the hub leads and nobody works on the job, it offers the same job again without an end, with a new ID and in the same round ([ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md)).
     The job stands only while the head waits for these rows alone.
     When a light check runs again or goes red, or the verdict does not read, the hub withdraws a job no session got yet, hands none to a device and offers none again.
     Stale facts prove none of this, and a push to the base branch alone makes them stale: until the next build the hub only hides such a job from the device and starts no session for it.
     It stays the same job, so the hour of [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md) and the growing waits between two starts and two hints go on.
     A resting session gets 15 minutes again to take the job before it is replaced when the job was hidden for more than 15 minutes; about 10 minutes can already suffice, since the contact the job keeps may be five minutes old.
     A shorter time hidden does not stop these minutes, so the job may have been listed for less than 15 minutes when the session is replaced.
     While the job is hidden, the state names the read reason of the facts, as in the step `checks`.
     Facts that stay stale for `CHECKS_WAIT` (6 hours) end the wait as in that step: the hub withdraws the job and gives the job `ask`.
     That holds for the head of a fork too: its light checks ran before the job came, so its own wait for their first run ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum on forks) is over.
     A hidden job holds back no job `hand_back` of another pull request of the task.
     Once the light checks are green again and the rows still open, it comes again in the same round.
     The hub looks for no earlier heavy work when it offers the job again: the report names only the runs whose row is not in the branch yet, and the text of the job tells the session to start none of them that already runs.
     That job names the hub's own verdict as its reason and sends the session to the whole report of the script, whatever GitHub shows: nobody waits for a commit status, since there is none while a run is open.
     A verdict the hub could not read gives no job, since nobody knows yet that anything is due.
     A head without that Review 1 gets Review 1, or the fix of its findings, first.
   - What an edit cures, such as a test in no run or a row without a run, stays part of the light checks, and so do the measured response times, which come before Review 1.
10. Review 2 waits for the light checks in the working mode `coordinator` too ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
    After a clean Review 1 the hub orders no Review 2 while the light checks are queued, run, have not started or cannot be read, at most `CHECKS_WAIT`; a red one gives the fix first.
    A gate that holds the head until those checks are green says so already while they run, so the facts name a running check of their own (`checks_running`), and only a head without one counts as held.
    Three heads do not wait, because nothing would end the wait: that of a fork of which at least one required light workflow still has no run, one whose checks are held without a red or running one, and, by review comments, a draft whose label `ci` comes only with the job of Review 2.
11. The light checks of a push to `develop`, `staging` and `main` read the rows as before.
    No Review 1 and no heavy run of a pull request waits for them.
    The amendment on open runs below changes nothing here: on such a push the lists are judged whole, so a run without a renewed row, also one still open, is red there.

### Amendment of 2026-12-28: the obligation is a setting

The hub named the repositories that owe the verdict in a constant of its code.
A rule of the organization about a repository is a setting ([ADR-1153, amendment of 2026-12-26](1153-a-merge-never-waives-review-2-or-its-fixes.md#amendment-2026-12-26-when-the-hub-merges-is-a-setting)), so it is the field `verified_rows` of the merge rule now, as `repair_ignores` is ([ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)).

- An admin sets it on the page "When the hub merges" or with `agent-platform repo merge-rule set --verified-rows on|off`; each change is the audit row `org.merge_rule`, and the next build of the facts follows it.
- The verdict belongs to a head, whatever the base of its pull request, so one rule of the repository with it holds for all of them.
  A rule of `main` never takes it: a release pull request owes no such verdict.
- The migration that adds the field writes it for `develop` of `DFXswiss/agent` in every organization that keeps the repository, so that repository goes on owing the verdict without a manual step.
  Every other rule starts with `off`, as without a rule.
  It writes that once: an organization that adds the repository later starts without the duty until its admin sets the field.
- The owner's order for it, in the owner's words: «ich will die pflicht regeln im agent, nicht im github».
  What that covers: the agent holds the obligation as its setting, and the hub alone enforces it, at Ready, Review 2 and the merge.
  No ruleset, branch protection or required check of GitHub names it.
  What it does not cover: which rows are due and whether they passed is still computed by the script of the branch in its light workflow, and the hub reads that from the annotation of the job.
  A repository without the setting still counts a commit status `heavy test rows` as it stands.
- How a verdict is read stays in the code: the workflow file, the name of its job and the title of the annotation are the same in every repository.
  An admin sets the field only for a repository whose light workflow names its verdict in that form; elsewhere no head would ever be judged, and none would become Ready.

### Amendment of 2026-12-28: an open run has no result

At a head with a clean Review 1 and green light checks, `heavy test rows` was red for nine heavy runs without a row.
These nine runs were still running, and none had failed.
The owner's order of that day, in the owner's words: «ein noch laufender test darf nicht rote ci produzieren»
To a status that stays pending without an end: «das ist für mich keine option»
And the design: «der entsprechende check sollte halt nur anlaufen wenn es überhaupt eine chance gibt dass er grün wird»

- The order was given for the head of a pull request, and this amendment applies it to such heads.
  A push to `develop` keeps its judgement of the whole lists (point 11).
- The light workflow still evaluates the rows at every head, because only that tells which runs are due; what waits for a final answer is the commit status.
- So the commit status `heavy test rows` is posted at a head only when it can be judged finally: every heavy run due at this head has its row there, passed, failed or validly ignored.
  It is `success` when all passed or are ignored, and `failure` when one failed and is not ignored or an entry is not valid.
- While one due run has no row, no status of that name is posted, whether the run waits, runs or was never started, and also when another one already failed.
  The rows make a new head, and its light checks post the result there.
- Nothing gets looser by it.
  The hub reads the annotation, which says that the rows are open and names the runs, and keeps the state `open` for the head.
  Such a head is neither red nor green: the hub sets no Ready, refuses one a session asks for, orders no Review 2 and merges nothing.
- The job `fix_checks` for the runs comes from that state, once, as soon as the light checks are green; it waits for no red check.
- No missing status counts as green where the hub could know better.
  A head of a fork at which the light workflow ran owes the verdict as well, since no red status would hold it any more.
- A posted status never disappears on GitHub.
  Where time alone opens a run again at a judged head, such as a row that got too old, the older status stays visible, while the hub follows the newer annotation.
  GitHub deletes no status, and only a status that stays pending could replace it, which the owner refused.
  So a green status is no proof for a merge by hand either (point 9).
- A branch whose script is older than this amendment still posts a red status for open runs until it takes `develop` in.
  Its annotation is a warning for a failed run as well, so the hub reads its head as open: that holds it, and the job for the runs follows in both cases.

## Consequences

- A pull request that touches a heavy run gets the light checks twice: at the head with the change and at the head with the rows.
  All its heavy runs therefore run at one head, and their rows go into one commit.
- Review 2 is given at the head with the rows; one the hub ordered before a light check ran again or a row was missing keeps its job.
- A heavy run that fails for the change itself is repaired in a new head, which starts again with Review 1.
- The head with the rows is a new head: by point 6 it needs the light checks again, the reviews are carried, and its `heavy test rows` turns green with them.
- A branch whose workflow file is older than this decision still has the rows inside its light checks and names no `heavy test rows`; it takes `develop` in once.
  Its light checks hold it, and a missing result holds nothing there.
- Nothing refuses a `test.run` of a heavy run or a workflow started with a person's own access while the light checks are not green.
  Enforcing that is a change of its own.
- Whoever may only post commit statuses can no longer turn the check green.
  Whoever may write to the branch still can, because the workflow file and the script that judge the rows are those of the branch, as with every light check; a review sees such a change, and the release reads the rows themselves (ADR-2559).
- A posted `heavy test rows` that is red still holds the merge, though the annotation is green: GitHub then calls the head `unstable`, and the hub merges no such head.
  That errs on the safe side, and a new run of the light checks posts the status again.
- When a re-run turns the red light check of a delivered `fix_checks` green and only the rows are open, the head gets a job of its own for the rows.
  It comes at once when nobody works on the pull request any more, and at the latest `CHECKS_WAIT` after the job before.
  A light check that goes red after the job for the rows gets its job in the same way.
  Neither job tells the session to end Review 1 once that review has its result.
- The build of the facts reads the annotations of one ended job more per head in the ordinary case.
  At worst it asks once more for all attempts and once for the workflow file, and reads the annotations of 21 jobs: the last one, up to ten earlier attempts it may be a copy of, and up to ten jobs of other runs.
  With more jobs of other runs than that, it calls the head not judged.
  Where it asks for all attempts, it also reads the list of the jobs of a run's latest attempt.
  It does so once for each run in a later attempt than its first.
  For a run in its first attempt it does so only where the list of all attempts names no job of it and the run was neither cancelled nor skipped, nor stopped before it started.
  For jobs in a check suite of no run it read, it asks for the run of up to ten suites for each of the two lists of jobs, and calls the head not judged with more.
  The annotations of an ended job never change, so they are read once; all of it happens in the background, never in a request.

## Alternatives considered

- **Rows before Review 1, as until now**: one head less, but the most expensive runs then test a change no one has reviewed.
- **An exception for a light check that is red only for a missing row**: the owner did not accept it, since each session would then decide which red counts and "fully green" would hold no more.
- **A workflow or job of its own for the rows**: it needs another runner and another start, and a red job of `platform-pr-check` would make that light workflow red.
- **A new Review 1 for a commit that only enters rows**, as this decision first said: the owner did not accept it, since a CSV file is no change.
- **A pending status while runs are open, or while one runs**: the owner did not accept it, since a run that is never started or gets lost would leave it pending without an end.
- **Trust the commit status by its creator**: the hub's copy of a status names the login alone, the login of every workflow of the repository is the same, and it says nothing of the run or the commit it judged.
