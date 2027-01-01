# ADR-3794: A run that is running shows as running on the pull request

Status: Accepted (2026-12-28), on the owner's order of that day.
It amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): a dispatched run posts its result, and a commit status `pending` only over an earlier result of the same commit.
It amends [ADR-2915](2915-the-state-of-the-light-checks-on-the-pull-page.md): the entry `agent/light-checks` is a check run of the App, no commit status.
It amends [ADR-1759](1759-one-github-app-for-dfx-agent.md) section 3: the role `coordinator` gets the operation `run.display`, which writes check runs that only show something.
It amends [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md) point 1, [ADR-863](863-heavy-suites-only-by-manual-start.md) and [ADR-889](889-one-ci-start-rule.md): a heavy workflow starts only on the branch of an open pull request, with the exceptions of point 9.
It changes the statements on `pending` in [ADR-902](902-no-ci-before-review-1.md), [ADR-957](957-fewer-ci-runs-per-head.md), [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md) and [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md).
Point 9 is ended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): the heavy workflows it names are removed.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The hub shows every run started with `workflow_dispatch` on the head of an open pull request of a core repository as a check run of the App `dfx-agent`.
  It is `in_progress` while the run goes, gets the run's own conclusion at its end and links the run.
  It is a display: no gate and no rule reads it as a check, and no display can carry the name of a verdict.
  No commit status is posted as `pending` for something that runs, except over an earlier result of the same commit.
  Every heavy workflow refuses a branch that is not the head of an open pull request; point 9 names the exceptions.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner looked at a pull request whose heavy runs were running, saw a yellow dot with "Waiting for status to be reported" and ordered on 2026-12-28, word for word:
  - «ein noch laufender test darf nicht rote ci produzieren»
  - «der entsprechende check sollte halt nur anlaufen wenn es überhaupt eine chance gibt dass er grün wird»
  - «das gelbe symbol ist das warten symbol, nicht das symbol für laufende runns»
  - «ich sehe die schweren läufe im pr nicht»
  - «stelle sicher dass das im gesamten repo und in allen A38 Repos korrekt dargestellt wird»
  - «sollte das nicht automatisch erfolgen?», about the end of such an entry that somebody set by hand: yes, the system itself sets the start and the end.
  - «wie stellen wir sicher dass du es in zukunft immer richtig machst?», after a run of `due-tests.yml` started on a helper branch stayed invisible on the pull request it was meant for.
  - Heavy runs start only on the branch of the pull request, as his answer to the same case.
  - «ich will die pflicht regeln im agent, nicht im github»: no check is required in GitHub's branch protection, and the rules stay in the agent.
- GitHub draws a commit status `pending` always as the yellow dot of something that waits, and only a check run `in_progress` with the turning symbol.
- GitHub lists no check run of a dispatched run in a pull request's checks (ADR-2111), so such a run showed only through the statuses its workflow posted itself, and `due-tests` and `platform-hub-volume` post none.
- A check run made with the workflow token lands in a check suite of GitHub Actions the page does not show (ADR-2111, #2526).
  A check run of another App on the head does show: the page of DFXswiss/app#1228 lists one of GitHub's own App `CodeQL`.
- That a check run of the App `dfx-agent` shows, and shows as running, was tried on 2026-12-28 with the owner's approval on pull request #3588, whose head `c144e28d` had the dispatched run 52268470995.
  The production hub made the check run `due tests` (id 161654627431) with an installation token narrowed to metadata at read and checks at write.
  While it was `in_progress`, `gh pr view --json statusCheckRollup` listed it as a `CheckRun` with the status `IN_PROGRESS`; after its end the same command listed it as `COMPLETED` with `SUCCESS`.
  Nobody took a picture of the page in a browser, so what is proven is the list GitHub draws the symbols from, not the drawn symbol.
- A check run an App opened stays `in_progress` until the App ends it, or GitHub ends it itself as `stale` after 14 days.

## Decision

1. **One check run per dispatched run.**
   The job `prflow.run_checks` (`agent_hub.prflow.runchecks`) makes one check run of the App `dfx-agent` for every run of the event `workflow_dispatch` whose commit is the head of an open pull request of a listed, coordinated core repository the App may write.
   It covers every workflow the repository has and every starter: the hub, a gate, a session or a person.
   No list of workflows stands in the code.
   A run whose title names another commit than the head gets none unless it succeeded: a start sent for one head can land on the next, where the workflow refuses it, and that red says nothing about the new head.
   A run of another branch that stands on the same commit gets none either: its workflow refuses that branch (point 9), and a red of that says nothing about the pull request.
2. **Start and end come from the system.**
   The check run is created `in_progress` when the hub's mirror of the `workflow_run` deliveries holds the run as started, and becomes `completed` with the run's conclusion when the mirror holds its end.
   A queued run gets none, because that would be a third write; a run first seen after its end gets one write with its result.
   A run that skipped every job gets none.
   The name is the workflow's name as GitHub shows it, and the link is the run.
3. **Nothing runs for ever.**
   A check run that says its run goes is followed until it ends, also after a push, a merge or the closing of the pull request.
   The job reads the database alone (E-93); the end comes from the hub's mirror, and the central synchronization asks GitHub to send a lost delivery again, for three days.
   A run without any news for four days gets its check run closed as `cancelled` with the words "no end arrived", never as passed.
   An end that still arrives later gets a check run of its own with the real result, however old it is and also on a commit that is no head any more: GitHub would show the run there as cancelled for good.
   Each creation is stored before it is sent, so a hub that stops between the request and its answer still knows of it.
   Such a creation, like every one without a usable answer, is found again in the mirror by its name and by the run it was sent for.
   One that has already ended counts as the result only when it was sent for the same attempt and says the same conclusion.
   When its delivery arrives only after a second check run was made, no row names the first one.
   The job therefore also closes every unfinished check run of the App that no row names, with the result of its run, and tries again after an hour while it stays open.
   It does so two minutes after that result was sent at the earliest, and later when many unfinished check runs stand before it, since one pass looks through 1,000 of them.
   This also covers `agent/light-checks`.
4. **A display is never a verdict.**
   A check run of the App whose name does not begin with `agent/`, and `agent/light-checks`, is a display (`agent_hub.dfx_app.display.shown`).
   The ID or the slug alone names the App, but nothing the check run or its check suite names may contradict it: then the check run counts as a check.
   Since nothing proves who posted such a check run, the hub lets it neither replace another App's run of its name nor be replaced (#4560), and the Ready checks of the command line tool do the same (#4628).
   The same holds for a check run that names no App's ID, unless it names the slug of the hub's App and nothing contradicts it.
   The proof may change while the run goes on: the hub then moves the run to the row it belongs to, so it counts once (#4628).
   For that the hub may delete a row of `hub.core_check`, which `hub.row_history` keeps.
   The other way, a mark that such a row counts no more, would have asked every reader of the table to know it.
   Every reader of the checks of a head leaves it out: the facts and rules of auto-merge, the merge executor, the approval gate, the release gate's inputs, the mirror's rollup, the pull reader, the runner's reads, the coordinator, and the Ready checks and the push step of the command line tool.
   They judge the run itself, by what they read before.
   Two of them ask GitHub only for the ID of the check suite's App and so cannot see what contradicts it: the pull reader (`agent_hub.pulls.graphql`) and the runner's query of a pull request (`agent_runner.github.pullquery`).
   The push step (`agent run`) and the coordinator take the displays from the hub, which leaves out every name another check or commit status it knows carries, in whatever case.
   What is left is a check the hub does not know yet, since the mirror may be five seconds behind: only GitHub's list shows it, and `gh` prints neither the App nor the ID of an entry.
   So whatever is ambiguous is a check, and an entry of that list is a display only when all of this holds:
   - It is the only entry of its name in the whole list, of any kind, in whatever case and also counting the jobs of workflows.
     GitHub keeps the check runs of each App in a check suite of its own, so a check of another App stands beside the display and never in its place.
   - The hub knows a display with its name, exactly its status, its conclusion and GitHub's time of that state: the end of a check run that ended, else its start.
     The hub names of each name only the newest display, since GitHub shows no older one, and only one whose delivery holds that time.
     Without it the mirror keeps another time in its place, which is no evidence, so such a display counts.
   - The hub had stored that display ten seconds before the caller began to read GitHub's list.
     The caller reads the list first and the hub after it, so a display that came in between is not in the list yet, and a check with its name would stand there alone.
     The times of a display say nothing about that, because the hub sets them to those of the run.
     The caller measures how long ago its read began by the monotonic and by the wall clock and takes the larger time, since the first may stand still while the computer sleeps.

   Every other entry counts, so a display whose change the hub has not read yet, or read only seconds ago, holds the head for that moment.
   GitHub sends no delivery when a check run only goes from `queued` to `in_progress`, so `agent/light-checks` counts from then until its end; the light checks run meanwhile, and the head is not ready anyway.
   The hub sends no start with a `queued` entry: nothing has started, and GitHub would count the wait as time the checks ran.
   Where GitHub's list then shows no start, the entry matches nothing and counts until it ends.
   A commit status is never a display: of a context GitHub shows only the newest status, whoever posted it.
   So a status `agent/light-checks` that did not pass, from before this decision, holds its old head until the next push.
   A passed entry without a workflow proves no run to the coordinator unless every check of its name the hub keeps has the status `completed` and the same conclusion, also while the hub says nothing.
   Commit statuses prove it, but not the hub's own: `agent/light-checks`, and `agent/hub`, which is `success` whatever it says.
   `gh pr checks` lists of one name, workflow and event only the newest entry, so the step judges those without a workflow in `statusCheckRollup`, which drops none.
   That list is read a moment later: a failure there without a workflow is the one of `statusCheckRollup` only when name, state, link, start and end are the same, and counts otherwise.
   A job of a workflow is judged in the later list.
   One of `statusCheckRollup` that is missing there, or whose newest entry there began earlier, stops the step, since that list is then of another head.
   On one head it never does: `gh pr checks` keeps the entry that began last, so its newest start is at least the one of `statusCheckRollup`.
   One gap of `gh pr checks` stays as it was: two workflow files with the same workflow name, job name and event hide each other there.
   Neither list names the file, and the hub's answer names a workflow by its name only.
   Counting every run apart would hold a normal pull request until its next push: a label or a change of the draft state starts a workflow again on the same head and often cancels the earlier run.
   That is one more field of its one `gh pr view`, no further request, and so opens no new way to GitHub beside the gap of E-93 that this step already is.
5. **No display can carry the name of a verdict.**
   The operation `run.display` (role `coordinator`, metadata at read, checks at write) sends one form of body only and refuses each of these names before anything reaches GitHub:
   - `agent/approval` and every other name with `agent/` but `agent/light-checks`,
   - the names in `display.VERDICTS`, such as `release gate` and `heavy test rows`,
   - every name that ends with ` (workflow_dispatch)`.

   A change of a check run names it again, so it can never turn the approval's own check run green.
   The catalogue still refuses `checks: write` for every operation but this one, `ci.checks` and those of the role `approval`.
   `ci.checks` writes the results of the hub's own CI controller and no display ([ADR-4550](4550-the-ci-controllers-checks-show-as-running.md)); it refuses `agent/light-checks` and every name `run.display` may write.
   A workflow whose name is reserved, or is a check its repository's trusted lifecycle requires, shows as `run of <name>`.
6. **No `pending` for something that runs.**
   The workflows of this repository post no `pending` at the start of a first run; they post their result as before, so every reader of a result keeps it.
   A run that repeats an earlier one on the same commit is the exception.
   Its first step replaces an earlier result of its context by `pending`, and posts nothing where none stands or where `pending` stands already.
   The reason beside the owner's sentence «das gelbe symbol ist das warten symbol, nicht das symbol für laufende runns» is his other one, «ein noch laufender test darf nicht rote ci produzieren».
   The old red would stand on GitHub's page and in every reader of the hub until the new run ends, because a failed status decides first.
   GitHub deletes no status and has no state for "running", so `pending` is the only one that is neither red nor a false green.
   The yellow dot then stands beside the check run that shows the run as running, and its text says that the earlier result no longer counts.
   Every job that begins a run does this, and a job that waits for others does it when the run is repeated, so "Re-run failed jobs" is covered as well.
   In `platform-pr-check` the job `begin` does it beside the parts and the job `check` in a repeat: the parts run code of the branch, so they hold no token that writes ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early) point 3).
   "Re-run failed jobs" leaves `begin` out when it passed, so there the red result of that run stays until `check` begins after the parts; it is never a false green, and the check run `check` waits meanwhile.
   Only the last job `cancelled` of `test.yml`, `platform-runner.yml` and `platform-web-e2e.yml` does not: it posts nothing but the end of a run that was cut off.
   A read or a post GitHub refuses three times only leaves a warning, because the step must not stop the tests.
   The verdicts on the two lists of the release gate, `heavy results check` and `response times check`, stay while the light checks are repeated: they judge the files of the commit, not a run, and the step that posts them is skipped when the static checks fail.
   A final verdict of `heavy test rows` stays for the same reason.
   `release source branch` stays as well: its run ends within seconds, and only a run for a head that a newer one replaced or that is merged already posts `pending`, since nothing judges that head ([ADR-943](943-release-pull-request-within-seconds.md)).
   A start of `platform-heavy-results-check` replaces its own earlier verdict in the same way.
   The gate `ci-after-review-1.yml` posts nothing before a dispatch, and `error` when GitHub refuses it.
   A `pending` that says something waits stays, and is posted only while nothing of it runs:
   - `light checks of develop` is posted `pending` only on a head for which no light run goes or has finished.
     While a run goes, its own check runs show it.
     A run that is only queued does not go yet and may be cancelled before a job of it starts, so the release automation waits up to 30 seconds for its start and then posts `pending`.
   - `release gate` posts nothing while all it waits for are light checks that run and it has not spoken on this head yet.
     When it also waits for something nobody started or for a run GitHub has not begun yet, or already has a status there, it posts `pending`, and its text names what waits and what runs apart.

   GitHub cannot show the rest otherwise: a commit status has only the states `error`, `failure`, `pending` and `success`, none of them means "running", and a status can be replaced but never deleted.
   So a head whose gate once said `pending` cannot go back to having none, and any other state would be a false verdict.
7. **`agent/light-checks` is a check run.**
   It is `queued` with the reason while the checks wait, also while their run waits in GitHub's queue, `in_progress` while they run and `completed` at their end.
   A commit status cannot be deleted, so a head that got the entry as a status before this decision keeps it as a status until the next push; that status says `pending` at most until its checks end.
8. **No required check, no feature switch.**
   No ruleset may require a display.
   It runs in every environment whose hub keeps the mirror and has the App; a development or staging hub has none and writes nothing.

9. **A heavy run belongs on the branch of its pull request.**
   A run on another branch is on no head of a pull request, so no check run can show it there.
   The first step of `due-tests.yml`, `test.yml`, `platform-runner.yml`, `platform-web.yml`, `platform-web-e2e.yml`, `platform-guest-linux.yml`, `platform-hub-volume.yml` and `heavy-results.yml` refuses, before it checks anything out, every ref that is not the head branch of an open pull request of this repository.
   It refuses as well when GitHub gives no usable answer after three tries.
   A refused start posts no commit status, because it says nothing about the commit.
   So a refused repeat also leaves the earlier result as it is.
   The jobs after the first ones run nothing of a refused branch either.
   A run counts as refused when every first job that asked was refused; one whose first shard ran posts its result.
   A first job reports its own cancelled end only after it accepted the branch: cancelled before it asked, it cannot know whether another first job was refused.
   The last job `cancelled` of the suite knows every answer and posts the end of a run in which nobody asked.
   The jobs of `platform-web.yml` and `platform-guest-linux.yml` have no such job after them; cancelled before they asked they post nothing, as when they are cancelled in the queue, and they took no earlier result off by then.
   A first job that ended before it asked, for example in the setup of its runner, neither refused nor accepted: `merge` of `platform-web-e2e.yml` checks a branch out only when a first job accepted it, and a run in which none asked still posts its red.
   One case does not leave the earlier result: a person repeats only some of the first jobs of a run, for example one shard, and the branch is refused then.
   GitHub keeps what the other first jobs said in the earlier attempt, so the run counts as accepted: its last job posts `pending` and then `failure` over the earlier result.
   That is never a false green, a repeat runs the same commit the branch was accepted with, and a new run on the branch of an open pull request replaces the red.
   It stays so because judging each attempt apart needs an order of the attempts in every condition, and how GitHub merges the outputs of a matrix of which one shard is repeated cannot be tested here.
   The exceptions, each with its reason:
   - `develop`, `staging` and `main` pass everywhere but in `due-tests.yml`: a release needs results of these branches, also at a moment without an open release pull request.
     `due-tests.yml` runs what a branch changes against `develop`, so it needs a pull request; `develop` and `staging` pass there while their release pull request is open, because they are its head.
   - The calls of `heavy-results.yml` skip the step: they test a commit of `develop`, and the first job of the calling run already judged the ref.
   - A storage comparison (`storage_comparison` of `platform-runner.yml`) skips it: it measures the runner's disk, is no result of the suite and belongs on a commit that is no pull request's head, because it always ends red.

   `platform-hub-volume.yml` measures the branch it was started on; its input `ref` stays for the hub, which names that same branch, and any other value is refused.

## The other core repositories

The hub shows the runs of every listed core repository without a change there.
What remains there is the yellow dot their own workflows post, one pull request each:

- DFXswiss/app: `.github/workflows/pr.yml` posts `PR CI / ...` as `pending` at the start of a dispatched run; that post stays only over an earlier result (point 6), and the result stays.
- DFXswiss/wallet-api: the same for `Wallet API CI / ...`.
- DFXswiss/front-api: the same for `test (workflow_dispatch)`.
- The repositories whose checks a runner's CI controller reports, DFXswiss/backend among them: with its setting `reports` at `statuses` a running check is a `pending` status.
  [ADR-4550](4550-the-ci-controllers-checks-show-as-running.md) decides on `check_runs` for all of them: the controller creates the check run of a running check `in_progress` and ends each of its runs itself, and the hub reads the App's check runs beside the statuses.
  The setting is changed by hand after the hub's release, repository by repository ([runbook](../runbooks/ci-controller.md#check-runs-instead-of-statuses)); until then they show the yellow dot.
  Where the hub runs the checks itself, because no controller on a device asks any more, it writes the same check runs without a setting.

Each repository's own readers of the `pending` state are checked in its pull request before the post goes.

## Consequences

- Two writes to GitHub for each dispatched run, one when the hub first sees it ended, and no read at all.
  A check run that no row names costs one more, from what the same budget has left.
- The entry of the light checks costs as many writes as before, and one more when its run was seen in the queue: from `queued` to `in_progress`.
  Both jobs, and the results of the hub's CI controller (ADR-4550), take their writes from the one budget all such writes of the hub share (`agent_hub.prflow.live`), at most 380 an hour.
  It stays below GitHub's secondary limits of 80 content-creating requests a minute and 500 an hour.
  When the budget is used up, the ends go first, then the starts, then results never shown; the rest waits for a later pass.
- A heavy run on a branch without a pull request is no longer possible; open the draft first.
- A first run costs one read of the commit's statuses with its own token in each job that begins it, and posts one status less.
- GitHub counts a display in its word on the merge, `unstable`, as it counted the status; `checks.only_hub_statuses_open` leaves that to the hub.
- A click on "Re-run" at a display on GitHub starts nothing; the link leads to the run, which can be run again there.
- The link of a check run opens GitHub's page of it first, which leads on to the run.
- A run repeated by hand gets a new check run after the first one ended, and GitHub shows the newest of a name.
- A run started again on the same head takes the earlier result off within seconds of its start: GitHub's page, Ready, auto-merge, the coordinator and the stored CI read `pending` until the new result.
  Between the start of the run and its first step, while it waits for a runner, the earlier result still stands.
  `tests/platform/test_repeated_run.py` runs the first steps of the workflow files and gives what stands then to each of these readers.
- A run that is cancelled or runs out of time posts `error`.
  Only one that GitHub kills without its last step leaves the `pending` it posted, or nothing where none stood before, and its check run shows that it was cut off ("Limits" of ADR-957).
- A repository the App loses access to keeps what its check runs said last, until GitHub ends them after 14 days.
- A `queued` entry of the light checks on a head pushed over stays as it is, as its status did, until GitHub ends it after 14 days.
  Many of them can stand at once, so a pass that looks for check runs left behind reads 1,000 unfinished ones and the next pass goes on after them.
- The workflows change with the merge and the hub with its next release to production, so between the two a running run shows nothing, and its result as before.
- GitHub runs the file of the branch a run is started on, so a branch without the step of point 9 refuses nothing until it takes `develop` in.
- A runner or a command line tool older than this change counts a display as a check until it is updated.

## Alternatives

- A commit status with another word: GitHub draws every `pending` alike.
- A check run written by the workflow itself: it does not show for a dispatched run (ADR-2111, #2526), and every repository would need it in every workflow.
- An own operation for each workflow or a list of workflows: a new workflow would be invisible until somebody adds it.
- A read of the run at GitHub when its end is late: only the central synchronization reads GitHub (E-93), and it already asks for lost deliveries.
- The branch rule in the hub instead of the workflows: a person starts a run at GitHub without the hub.
- A third write for the queued state: it says little, since a run starts within seconds of its order or waits for a runner, and costs half as much again.
- A second App for the displays: the owner decided on one App (ADR-871).
