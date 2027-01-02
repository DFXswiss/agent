# ADR-4550: The checks of the CI controller show as running on the pull request

Status: Accepted (2026-12-30), amended twice on 2026-12-31, twice on 2027-01-01 and three times on 2027-01-02 (the last seven sections; each replaces what the text above it says otherwise).
It carries out for the repositories of the CI controller what [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) decided for the runs of GitHub Actions.
It amends [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 10: a check that starts is a new check run, no update of the queued one.
It amends [ADR-1759](1759-one-github-app-for-dfx-agent.md) section 3 and ADR-3794 point 5: the role `coordinator` gets the operation `ci.checks`, which writes the check runs of the hub's own CI controller and nothing else.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The CI controller reports its checks as check runs of the App `dfx-agent`: queued, running and ended each show as such on GitHub.
  The check run that says "running" is created `in_progress`, because GitHub tells the hub of a creation and an end only.
  The controller keeps which check runs are its own over a restart and ends every one of them.
  Where a repository's setting `reports` stays `statuses`, the default, nothing changes at the controller of a device.
  The hub's own controller, which leads once no device's does, writes check runs in the same way and has no setting.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On a pull request of a repository the CI controller serves, the symbol of a check has to say whether work goes on, as it does in this repository since ADR-3794.
- There the checks `agent/<name>` and the aggregate `agent/ci` are commit statuses.
  A queued and a running check are both `pending`, which GitHub draws as the yellow dot of something that waits.
- The controller could report check runs already (`reports`, ADR-871 section 10), but no repository used it, and it had three defects:
  - The aggregate's text is "1 of 2 running, ...", and only a text that begins with "running" was `in_progress`, so `agent/ci` stayed `queued` while checks ran.
  - A check that started moved its run from `queued` to `in_progress`.
    GitHub sends no delivery for that ([webhook-facts.md](../github-request-inventory/webhook-facts.md)), and the hub reads its mirror alone (E-93), so the hub never saw a start.
  - The numbers of the check runs were in memory only.
    After a restart of the controller each check got a second run, and the first stayed unfinished until GitHub ended it after 14 days.
- GitHub never moves a completed check run back, and neither a check run nor a commit status can be deleted.

## Decision

1. **The target is `check_runs` for every repository the controller serves.**
   `both` is no target: its `pending` status would stand as a yellow dot beside the check run.
   The default in code stays `statuses`, so an update of the controller alone changes nothing.
   The setting is changed by hand after the hub's release that reads both ([runbook, section 9](../runbooks/ci-controller.md#check-runs-instead-of-statuses)).
2. **A phase that begins is a new check run.**
   A new text of the same phase and the end update the run that stands.
   Every other change creates a run in the new phase, and then ends the run before it as `cancelled` with "no result of its own: the newer report of this name counts".
   - It is created first, so the newest run of a name is never an ended one that says nothing.
   - `cancelled` is no false green, and no gate takes it for a failure of the check.
   - The newest run of a name, by its ID, is the one that counts.
     The run before it can end some moments after the new one was created, so the time of the end says nothing.
   - The same report again writes nothing.
3. **The aggregate says "running" from the first start on.**
   Between two checks of a head, "0 of 3 running, ...", `agent/ci` stays `in_progress`.
   A head that waits for its review or for a label is `queued`.
4. **The controller keeps its check runs in a file.**
   `check-runs.json` in its spool, beside the ledger, holds for each repository, commit and name the last report, the number of its run and the runs still to be ended.
   That a run is asked for is written before the request is sent.
   After a request without an answer the controller reads its App's runs of that name first and takes up what it finds, so it never creates a second run blindly.
   Without the file, as after its loss, the App's runs on a commit are read once and the unfinished ones of the names reported there are ended.
5. **Every check run is ended by the controller that wrote it** (the tables below).
   The hub's sweep of displays leaves out every name that begins with `agent/`.
   What a device's controller left behind when it stopped, the hub ends once it leads.
6. **A refused check run loses no result.**
   Where GitHub answers `403`, the report goes out as a commit status, the log says `ci.check_run_forbidden`, and `agent_ci_github_errors_total{call="check_run"}` counts it.
   Once GitHub takes check runs again, the run is brought up to the last report, and the status follows it.
7. **A status that already stands is kept true.**
   At the change to `check_runs` the statuses of a head stay on it, and a `pending` one can never be deleted.
   The controller reads the App's statuses of each new head once.
   Where one stands on a name, every later report on that commit goes out as a status too, until the next push.
   So it is never a false green and never `pending` for ever; the yellow dot is gone with the next head, which gets check runs alone.
   Back to `statuses`, the unfinished runs are ended first and the status is posted after.
8. No feature switch: `reports` is the existing setting of a repository and chooses how a result is written.
9. **The hub's own controller writes check runs only** (`agent_hub.cicontrol.statuses`, `checkruns`).
   It leads once no device's controller has asked for its starts for 5 minutes ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P11a), and points 2, 3 and 7 hold for it.
   Every reader takes check runs, so it needs no setting.
   - It keeps its check runs in `hub.ci_report`, one row each, stored before the request goes out.
     A creation without a usable answer is looked up in the mirror of GitHub's deliveries for two minutes and sent again only when none arrived (amendment 2, point 6: only when the mirror proves it).
   - A commit status goes out only for a name of which one stands on the head already.
     `agent/migrations` stays a commit status there: it says `success` or `failure` and never waits.
   - Each write takes its room from the one budget of the hub's writes to GitHub (`agent_hub.prflow.live`, at most 380 an hour).
     When it is used up the pass ends, and the next one begins with the ends, then the new phases, then other words.
   - An unexpected error of one head is logged and ends no write of another; the head is tried again after a minute.
10. **The right of the hub's controller is the narrowest one** (`agent_hub.dfx_app.ci_checks`).
    `ci.checks` holds metadata at read and checks at write, creates and changes check runs and sends one form of body only.
    It refuses, before anything reaches GitHub:
    - `agent/approval`, in whatever case and with spaces around it,
    - `agent/light-checks`, which stays with `run.display`, `agent/migrations`, `agent/hub`, the names in `display.VERDICTS` and every other name that is not `agent/ci` or `agent/<check>` in the form a definition allows,
    - a change that does not name the check run again, so no check run of another name can turn green,
    - a body without the digest of the definition, unless it ends a check run as `cancelled`.

    A definition whose light check has one of these names is invalid, and `agent/ci` says so.
    The operation knows the form of a name and not the definition of the head.

## Who ends a check run

The controller of a device:

| What happens | Who ends the run, and when |
|---|---|
| The check ends | The report of its end, in the tick that learns of it; a refused end is sent again every tick |
| An ended check is started anew by a command | The ended run keeps its result; the new start is a run of its own, ended like the first |
| A check failed, GitHub did not take it, and the definition changed | The waiting `failure`, or the newer result it gives way to, once GitHub takes it; no poll ends the run before |
| A heavy check an earlier controller left open | Its last word "stopped: heavy checks never run in the CI" ([ADR-4552](4552-no-heavy-check-runs-in-the-ci.md)) |
| It starts, is held again or runs again after `runner_restarted` | The report of the new phase creates a run and ends the one before; a refused end is sent again at every poll |
| A new head, a changed definition, a head refused now | The last word of the head ("superseded by a newer head"), sent until GitHub takes it |
| The pull request is closed or merged, its last word is dropped or lost, or the definition names the check no more | The next poll, `cancelled` with "no result: this head is no longer checked" |
| Another followed pull request reports the name on the same commit | The report of that pull request, which is posted again |
| The controller restarts | The file names the runs: the resumed check goes on with its run, and the next complete poll ends what nobody reports |
| GitHub lost the run or refuses its end for good | It is forgotten; there is nothing left to end |

The hub's own controller (job `cicontrol.statuses`, every pass):

| What happens | Who ends the run, and when |
|---|---|
| The check ends, or its run is lost and counted as ended | The next pass, with the result |
| It starts, waits again, is retried or started anew | The pass that creates the run of the new phase ends the one before right after it |
| A new head, a closed or merged pull request | The next pass, with the last word of each check |
| A new definition | The next pass after the new runs stand, `cancelled` with "no result of its own" |
| The hub restarts between the request and the answer | The next pass finds the run in the mirror and goes on with it |
| The answer came so late that a second run was made, or a device's controller stopped and left its runs | The hub while it leads, after the times below |
| A device's controller asks again | The hub finishes the heads it took and takes no new one |
| GitHub does not take the end | The hub tries every minute for an hour, then every hour for 15 days |

The hub ends a run nobody ends any more once it said nothing for:

- 5 minutes, where the hub's own newer `agent/ci` stands on the head or the head is over,
- an hour, on an open head the hub does not check.

## What the hub reads

The hub reads the controller's checks from check runs, from statuses or from both, so each value of `reports` works and a change of it leaves no gap.

1. **Only a check run of the platform's own App is the controller's word** (`display.is_verdict`).
   It is told by the App's ID and slug, and its name begins with `agent/`; `agent/light-checks` is a display and none of them.
   A run of another App with such a name never passes a head, and a failed one stays a failed check.
2. **The start of the light checks** (`coordinator/light_begun.py`) is the status `agent/ci`, else the App's newest check run of that name in the hub's mirror.
   A `queued` run has not begun, and one that ended counts like a final status, by the same rule of time after the clean Review 1.
   One that is `in_progress` has begun, whenever it started: a check run keeps its start while its words change, so an early start of an admin or a head that runs for more than two hours would else be ordered again.
   - A status needs those times because `pending` also says "waits for the review" and may be the last word of a controller that stopped.
   - A check run says `queued` for the first.
   - For the second, a run is ended or replaced by a newer one as the tables above say: at the first poll of a device's controller that restarts, else by the hub, which leads after 5 minutes and checks the head itself.
3. **The aggregate of a merge** (`automerge/hubfacts.py`) is the status, the check run, or the deciding one of both.
   The digest of the definition stands in `external_id`, which the mirror does not keep, so GitHub's full list of the runs `agent/ci` of the head is read, one request more, and only where such a run is listed.
   The run with the highest ID counts.
   Of a status and a run the newer one decides where their times lie more than 60 seconds apart; else the one further from passing does.
   A list that does not read, or that contradicts the mirror on an ended run, counts none: the head waits and is judged again.
   A run the mirror shows as `queued` and GitHub as `in_progress` is no contradiction, since GitHub reports that change to nobody.
4. **`agent/migrations`** (`automerge/rules/checks.py`, `automerge/rules/migrations.py`) counts in either form; where both stand, the worse one.
   One case is different: a `success` of the App posted more than 60 seconds after an unfinished run began wins over that run, as a controller that stopped leaves it.
   A run that ended is never lifted.
5. **Of two runs of one name the higher ID stays** (`pulls/handoff.py`, `pulls/graphql.py`), so an earlier run that ends late replaces no newer one that runs.
   The facts of a merge do the same for the runs `agent/<check>` (`automerge/hubfacts.py`, `_newest_reported`).
   GitHub's list of the latest runs goes by the time of the end, and a replaced run whose end GitHub took late may have ended last.
   So where the newest run listed is `cancelled`, GitHub's full list of that name is read, one request for such a name, and the highest ID counts.
6. **A queued check of the controller is no work that goes on** (`coordinator/store.py`), since it can wait for the very review it would hold back.
7. **A check run of a heavy check counts as little as its status** ([ADR-4552](4552-no-heavy-check-runs-in-the-ci.md); `automerge/rules/checks.py`, `without_heavy_runs`), so the last word about such a check holds no merge.
   A run of another App with that name stays a check of the head.

## Consequences

- Writes: a head with N checks that start and end each on its own costs 5N + 3 writes instead of 4N + 2 (six checks: 33 instead of 26), because each start creates one run and ends one.
  There is one read more for each new head.
  An installation may send at least 5 000 requests an hour (ADR-871) and create content 500 times an hour (ADR-3794): with six checks the writes of 15 heads an hour stay below the lower limit, where statuses allow 19.
  The writes go through the same budget as before ([ADR-1051](1051-github-budget-shared-across-the-executors.md)), and a write that has to wait is sent by a later tick.
- Writes of the hub's controller: four for each check and for `agent/ci` (waiting, running, the end of the waiting run, the result) instead of three, and one for each further change of the words.
  Ends come first when the budget is used up, so a head may show "waiting" longer than it waits, but no ended check shows as running for long.
- A controller that is uninstalled leaves its unfinished runs to the hub, which ends them once it leads.
  In a repository the hub does not check (`light.PLATFORM`) they stay until GitHub ends them after 14 days, so the runbook lets the checks end first.
- A run of the hub whose creation was answered more than two minutes late, after a device's controller took the lead back, stays until the hub leads again or GitHub ends it.
- The hub's release with these readers has to run before the setting changes: an older hub finds no `agent/ci`, so it orders the light checks again and merges nothing there.
- The merge gate of the runner reads both already (`merge.app_runs_of`), the newest run of a name by its ID.
- What is proven here is what the controllers send and what a double of GitHub makes of it.
  Two things GitHub alone can show are checked on a pull request after the change of the setting (runbook): the drawn symbol, and that the page keeps the newer, running check run of a name when the one before it is ended after it.

## Alternatives

- `both` as the target: the yellow dot would stay beside the check run.
- Ending the queued run before the new one is created: a creation GitHub refuses would leave an ended run without a result as the newest one.
- No check run before the check starts: a waiting check would not show at all, and its reason ("no room for a 4-core CI VM") would be lost.
- Reading the App's runs of every head after a restart instead of a file: reads for every open head at each start, and none of them names a commit whose pull request was closed meanwhile.
- The numbers in the ledger `open-heads.json`: it holds the heads with an open check only, and a run can outlive its head.
- A setting `reports` for the hub's controller: every reader takes check runs, so `statuses` would only bring the yellow dot back.
- `run.display` for the hub's controller: it writes what no gate reads, and a right for both could give a display the name of a verdict.
- The hub's sweep of displays as the closer of these runs: it does not know who leads, so it would end runs a device's controller still reports.
- One last status "see the check run" at the change of the setting: as `success` it is a false green, as `pending` it stays for ever.

## Amendment (2026-12-31, #4629)

The review of #4550 found that the controller of a device read GitHub for its own check runs ([E-93](../KONZEPT.md#e-93)), that the hub published a start only every five seconds ([E-105](../KONZEPT.md#e-105)), and that a run nobody continues could hold a head for good.

1. **The controller of a device asks the hub, never GitHub** (points 4 and 7 of the decision).
   `GET /v1/device/github-mirror/{owner}/{name}/ci-reports?head_sha=<sha>` answers what the App reported on a commit, from the mirror of GitHub's deliveries: its check runs, its statuses and `current`.
   - What is named there GitHub has.
     What is not named is missing at GitHub only while `current` is true: no delivery waits, none of the last hour is known as lost, the ledger was compared with GitHub's list within 90 seconds, and no list is cut.
   - After a creation without an answer the controller creates nothing and asks every 10 seconds.
     It takes up the run once the record names it.
     It creates one again only when a record that is current, asked for at least 2 minutes after the request, does not name it.
   - Where the hub cannot tell - an older hub, a repository it does not mirror, a hub that does not answer - the controller waits 10 minutes and then creates the run once, as [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) point 3 does.
     It keeps looking for the first one for a day and ends it when it appears, so at most one of the two stays without an end, and only where no record ever names it.
   - After the loss of its file the controller ends the unfinished runs the record names on the open heads.
     In the mode `statuses` it does not look for them; the reading in point 4 covers a head such a run stands on.
   - Its other reads of GitHub, such as the open pull requests, the reviews, the definitions and the archives, are not part of this decision and stay.
2. **A start and an end reach GitHub by the event** (point 9).
   The report of a device that a check started or ended wakes `cicontrol.statuses` in the process that took it.
   A start somebody orders and a change of a pull request wake `cicontrol.plan`, which wakes `cicontrol.statuses` once it changed something.
   The passes of 5 seconds stay as the net for an event that was lost.
   - A check that started and ended before its start was shown gets two writes: its run is created `in_progress` with the time it really started, and then completed.
   - It is never shown by its end alone.
     While the budget of the hub's writes has no room, GitHub shows the state before; then both writes follow.
   - A run that a fault of the platform cut before its start was written shows only the words of the next one.
3. **A check the definition no longer names ends as `neutral`** with "no check of this head any more: the definition does not name it".
   `neutral` is no failure for GitHub and never stands for a check that has to pass: the aggregate `agent/ci` is refused with it, and it carries the digest of the current definition.
   `ci.checks` may write `agent/migrations` for one purpose only: to end a run a device's controller left, as `neutral`.
   An ended head waits up to a minute for the new definition before its last word goes out.
4. **A newer verified result of the App decides in every reader** (`automerge/hubfacts.py`, `_counting`).
   The lists all judgements of a head are made from leave out a run of the App that ended `neutral`, and a run of the App that did not pass while a `success` of the App's own account, posted more than 60 seconds later under the same name, stands.
   - A run that failed is compared by the time it ended.
     One without a result, unfinished or `cancelled`, is compared by the time it began, since a controller may end a replaced run much later.
   - This replaces "a run that ended is never lifted" for `agent/migrations`: the status is the newer word of the same App, and the hub judges the migrations itself beside it.
   - The aggregate keeps its own rule, and a run or a status of anybody else lifts nothing.
   - Going back to `statuses`, the controller keeps the check run of a commit that has one up to date beside the status, instead of ending it as `cancelled`.
5. **The page shows the hub's judgement of the migrations** and judges no check itself.
   The route of a pull request answers `migrations`, taken from the kept facts of the head.
   Before, the page trusted every newer green status of that name, whoever posted it.
   Where the hub cannot judge a migration itself (a cut list of files, too many new ones, a declaration that does not fit), a green check counts for the merge only when the App posted it (`rules/migrations.py`, `proven`).
   A head without a migration shows no migration check.

## Amendment 2 (2026-12-31, #4670)

The review of #4629 found that the device still decided when to repeat a creation ([E-76](../KONZEPT.md#e-76)), that a delivery could wait unprojected while the mirror counted as current, and that the page's migration state was worked out by the read ([E-101](../KONZEPT.md#e-101)).

1. **The hub decides what becomes of a creation without an answer** (it replaces the second and the third item of point 1 of the first amendment).
   The controller gives each creation an ID before it sends it, keeps it in its file and names it in `POST /v1/device/github-mirror/{owner}/{name}/ci-reports`.
   The answer holds the record as before and one decision for each creation:

   | Decision | When | The controller |
   |---|---|---|
   | `adopt` | The record names a run that is newer than those the controller knew | takes the run up |
   | `wait` | Neither the record nor a bound says more | creates nothing and asks again |
   | `create`, `absent` | The record is current 2 minutes after the hub first heard of the attempt and names no run | sends the creation once more |
   | `create`, `unproven` | 10 minutes passed without a proof, and none was granted for this report before | sends it once more and still looks for the first run |
   | `stop` | The one creation of this report without a proof is spent | creates nothing and asks again |
   | `done` | An earlier creation is proven missing, or `stop` for a day | creates nothing; it may forget the creation once it follows the commit no more |

   - The bounds are only in the hub (`agent_hub.ghmirror.cireports`), and they count by the hub's clock.
   - The hub keeps each creation with the attempts it heard of and those it granted in `hub.ci_creation`.
     The same grant is answered until the controller names one attempt more, so neither a lost answer nor a restart of either side makes a second one.
   - The controller sends an attempt again only after its file says so.
   - **Only a device that serves the repository may ask:** it is assigned to a workgroup of the organization that lists the repository and has the hub coordinate it.
     For every other one nothing is stored or granted, and the answer is the same for a repository the hub does not know, so it tells nothing (amendment 3).
     Before, only the read was bound to the device's organizations, and an unrelated device got a grant after 10 minutes.
     "The mirror cannot tell" is another answer: `kept` false with decisions.
   - **A creation keeps its ID until it is settled:** the hub names its run, or GitHub answers a creation the hub granted.
     A later state of the check is no creation of its own: the controller names what it sent (`sent`) and what it has to say (`report`), and the hub decides.
     It grants one creation without a proof per report, so at most six for good; none at all would leave a check that ended shown as waiting.
     Before, the device compared the states itself, and after `done` it began anew with a new ID.
   - A run that ended otherwise than the controller sent it is not taken up: it is an older one of the same name.
   - **Fewer attempts than the hub knows** come from an older file: the hub answers `wait` with its own number, and the controller goes on with that one.
   - **After a new enrollment** the open creations belong to the device that asks, when it serves the repository for the same organization; the row before stays in the history.
     For an ID of another organization or another creation nothing is kept (amendment 3).
   - Where the hub does not decide on a creation, it answers what the controller does instead (amendment 3).
   - The route is a `POST` beside the `GET`, which stays for older runners, because a read may not record what it grants.
2. **A delivery that waits is no proof.**
   `current` is false while any stored delivery of the repository, or one whose repository is not known, waits for the projector, however short it waits.
   Before, one that waited less than 10 seconds did not count, so a creation delivered 119 seconds after it was sent could be declared missing.
   A delivery that never reached the hub shows only in the ledger's next comparison; the 2 minutes are longer than its 90 seconds.
   Such a lost delivery counts against a creation for good when it was sent after that creation, not only for an hour: it may be the one that named the run.
3. **Without a decision nothing is created.**
   A hub from before this route, or one that does not answer, leaves the check run of a lost creation out until it decides; before, the controller repeated it by itself after 10 minutes.
4. **The build of the merge facts stores what the page shows for the migrations** (`migrations_shown`: `passed`, `failed`, `pending`), and the route of a pull request reads that one field.
   Facts of a build from before the field show nothing: not judged, never passed.
   They are built anew with the next change of the head, or with the regular rebuild.
5. **A rerun of `agent/ci` that began while the pass wrote that it waits is shown running** (`cicontrol/checkruns.py`).
   The row of a run that waits holds the time before the read it stands on, so a start after that read is later than it.
6. **The hub's own controller goes by the same proof** (`cicontrol/checkruns.py`, `cireports.missing`; it replaces "for two minutes and sent again only when none arrived" of point 9 of the decision).
   Before, it asked for the run alone, so one whose delivery waited for the projector or was lost was made a second time after two minutes.
   - It gets no creation without a proof, not even one: the hub holds the mirror itself, and a mirror that is behind catches up.
   - The two minutes count from the end of the request, not from the start of the pass that sent it.
     After a restart in between they count from when the new process first saw the open creation.
   - Until then the name keeps what GitHub shows, and the hub asks the mirror again every minute.
     Only that name and the aggregate `agent/ci`, which must not pass before it, are held back; the other checks of the head go on.
     A delivery sent after the creation that GitHub can never deliver again leaves the head so until a new commit or a new definition.
     The merge waits then; it never passes by it.

## Amendment 3 (2027-01-01, #4670)

The review of #4670 found that the device still held a fallback of its own ([E-76](../KONZEPT.md#e-76)): after a refusal of the hub, and after GitHub's `403`, the controller itself chose the commit status in place of the check run.
It also left a check run that was unfinished already beside that status for as long as the hub refused.

1. **That a report goes out as a commit status is a decision of the hub** (it replaces point 6 of the decision).
   `ci-reports` answers `status` with a reason, and the controller carries it out:

   | Reason | When |
   |---|---|
   | `not_served` | The hub does not decide on creations for this device |
   | `id_conflict` | The ID stands for a creation of another organization, commit or name |
   | `github_refused` | GitHub answered `403` to a write of a check run, and the controller named that report (`refused`) |

   - `not_served` holds where the device serves the repository for no organization of its own, and where the hub does not know or coordinate the repository.
   - After `id_conflict` the other creations of the question are decided as always.
   - `status` means: create no check run, post this report as a commit status, bring the unfinished check run of the name up to the report, and ask again.
     The next report tries the check run first after `github_refused`, so the check runs come back by themselves.
   - GitHub's `403` is the same defect: which form a report takes after a refusal is a choice between two ways, so it is the hub's as well.
     The hub stores nothing for it, since GitHub alone says whether the right is there.
   - The choice of the setting `reports` stays with the configuration; `both` posts each status without asking.
2. **Without that answer the controller does nothing by itself.**
   A refusal (`403`, `409` or any other), a hub that does not answer and one from before the route decide nothing: no check run is created, no report changes its form, and the controller asks again.
   So on a repository where the App lacks the right "Checks" the hub is released before the runner.
   Since #4953 the controller keeps the report GitHub refused in its file (`refused`) and asks the hub about it before the next check run of that name is written, its end included.
   Before, the refused write went to GitHub again every 10 seconds for as long as the hub did not answer, which was a repetition no hub had ordered.
   So a right that comes back shows only once the hub answers.
   Where the repository reports statuses as well, the last report of a name that waited for that answer is kept as owed and written as a check run by the next poll after it.
   It is tried once: refused again, it stays a status until the next report, or a missing right would cost a write with every poll.
3. **No check run stays unfinished beside a status.**
   A check run the controller knows, or one the hub's record names, says every phase of the report and ends with the result.

   | What happens | Who ends the run, and when |
   |---|---|
   | The hub answers `status` | The controller with the report of the end, again at every poll, after a `403` once the hub answered |
   | Nobody follows the commit any more | The controller at the next poll, `cancelled` |
   | A lost creation made a run after all | The controller, once the hub decides again and names it |
   | GitHub refuses every write of a check run | The controller, once GitHub takes them again |
   | The controller is gone | The hub while it leads, in the repositories it checks |
   | None of these ever happens | GitHub, after 14 days |

4. **A creation without a proof is granted for one report.**
   The answer names it (`report`), and the controller sends nothing else with it.
   A grant that was not spent goes over to what the controller has to say by then, so a grant for `queued` whose answer was lost is never used for `success` beside a second one for `success`.
   An answer the controller keeps for 10 seconds decides only on the same attempt and the same report; for another one it asks at once.
5. **The hub's number of attempts comes before anything else.**
   A controller with an older file gets `wait` with that number first, and only then its run.
   The hub keeps what the newest attempt said (`hub.ci_creation`, `sent`), so the ended run of that attempt is taken up although the file does not know it, and the same result is not created a second time.
6. **A lost creation holds up its own name and `agent/ci` alone, also where a head is over** (`cicontrol/statuses.py`; point 6 of amendment 2).
   The checks a new definition no longer names end all the same, and so do the older runs of a name on a head that is over for more than an hour.

## Amendment 4 (2027-01-01, #5066)

The review of #4670 found three ways in which a run could stand for another one or be made twice.

1. **A lost creation is known again by what it said**, its phase included (it adds to point 1 of amendment 2).
   - The device's side (`ghmirror/cireports.py`): with the answers to `queued` and to the granted `in_progress` both lost, the run that waited could be delivered first.
     The hub named it for the newest attempt, and the controller then made the one that runs a second time.
     Now the hub waits for a run that shows what that attempt sent; the earlier one is ended after it.
   - The hub's own side (`cicontrol/checkruns.py`, `_FIND`): it took the newest run of the name that it did not know.
     A green one the device's controller left right before the hub took over could stand for a lost red one.
   - The controller keeps in its file what it asked the run to show (`report`), since the words of `agent/ci` between two checks say `queued` or `in_progress` by what stood before.
2. **No check run is created without a note on the disk**, the first time as little as later.
   Before, a first one went out all the same; with its answer lost, a restart knew of nothing and made it again without asking.
   While the file cannot be written a check that begins shows no new check run, and a result whose run stands is written.
3. **A late run that is the newest of its name takes the last report.**
   Before, it was ended as `cancelled` and stood over the result.

## Amendment 5 (2027-01-02, #5479)

Three ways were left in which a check run was written without the hub's word, or an older result stood for a newer one.

1. **The controller's file forgets no refusal to make room** (it adds to point 2 of amendment 3).
   The file holds at most 10,000 names, and the oldest one with nothing left to do goes for a new one.
   A name whose report GitHub refused counted as one of those, so its next report was sent again without the hub's answer.
   - Now a name stays while its commit is followed and anything is open: a refusal, a creation without an answer, a run to end or a report that is owed.
   - **A file full of such names takes no new one.**
     The report of a new name is not sent as a check run and is made again later, like one that waits for the hub (`hub_awaited`, `ci.check_runs_full`).
     With `both` its commit status goes out all the same.
     To drop a name instead would write to GitHub unasked, and to go beyond the bound would let the file grow for as long as the hub is away.
   - There is room again once the hub answers for one of the names, or once nobody follows its commit: then a refusal is forgotten as well, since no report waits there.
2. **The end of a refused creation and its refusal are one write of the file.**
   Before, they were two, and a controller that stopped between them knew of neither and sent the creation again.
   Now a stop leaves the creation or the refusal, and the hub is asked about either.
3. **Only the newest unknown run of a name can answer a lost creation of the hub's own controller** (`cicontrol/checkruns.py`, `_FIND`; it adds to point 1 of amendment 4).
   Before, the lookup left out the runs that do not fit and then took the newest of the rest.
   So an older red run of a device's controller could stand for a lost red one while a newer green one stayed the newest at GitHub.
   Where the newest one does not fit, none is taken, and the creation is sent again once it is proven missing.
   Its run is then the newest of the name.

## Amendment 6 (2027-01-02, #5625)

**A commit whose record was not read whole yet is kept apart from the names** (`check-runs.json`, `unread`; it adds to point 1 of amendment 5).

- After a lost file the controller takes up the unfinished check runs the hub names, and only a name of the commit with a report of its own asked for them.
- With a full file the first run it took up could push that name out, also one that had ended.
  Once the run was ended nobody asked any more, and the next unfinished run stayed for good.
- Now each followed commit with a report of this start is noted until its record was read whole, also over a later restart, and every poll asks for it, whatever became of its names.
- The note goes with the commit, so there are never more of them than followed commits.
  The hub's answer serves both for ten seconds, so a commit with a name in the file usually costs no further question.
  It costs one more when its names are only taken up or `neutral`, or when the first loop of the poll takes more than ten seconds.

## Amendment 7 (2027-01-02, #5566)

GitHub shows the newest check run of a name, so that one has to say the last report.

1. **A last report without room in the file becomes a check run as well** (it adds to point 1 of amendment 5).
   With `both` the commit status counted as the whole report, so nobody made it again and its check run never came.
   The report still counts as made once its status is posted: made again, it would follow a newer result of another pull request on the commit.
   The controller remembers it, and a poll creates its check run once there is room.
   It remembers the last report of at most 10,000 names, in memory only.
   After a restart the followed heads report again, which makes the check run; a name forgotten beyond that number gets one with its next report.
   A draft whose ordered checks have ended is not followed again after a restart, so its report without room stays a commit status.
2. **An unfinished check run newer than the one the hub names takes the report.**
   Before, the controller ended it as `cancelled`, which then stood over the result.
   It is the same for one the hub's record of a commit names beside a report of this controller.
   An unfinished one under a newer run that ended never takes it, since nobody would see it there; it is ended.
   Where the record names a newer run that ended with something else than the last report, that report gets a new check run over it.
   This is the first creation for that state and rests on what the hub named; without an answer the hub decides on it as on every other one (E-76).
   That holds for a report made since the controller started.
   One it only read from its file may be older than what another controller reported meanwhile, so it gives way to every newer run it does not know, also with the hub's grant.
   A newer run that ended stands until the next report, and an unfinished one is ended as `cancelled`, as before this amendment: the saved report is never written into it.
   Without a grant such a report gets a new check run only once the hub's record is whole for everything from before the start (`settled`) and names nothing newer.
3. **The hub names no check run of a device's creation under a newer one that ended and is not the one looked for**, by its result or its time (`ghmirror/cireports.py`, `decide`).
   It is the rule of point 3 of amendment 5 for the device's controller: a lost failure was found again under a newer success, and the check stayed green.
   The creation counts as missing then and is sent again after the usual wait.
   The controller also writes the report to no earlier unfinished check run there, but makes a new one.
4. **The name of the file is synced before a creation goes out.**
   Its content was synced, its place in the directory was not, so a power cut could bring back the file of before, which knows of no creation.
   The controller's ledger is kept in the same way.
5. **A file without the list `unread` names the commits of its names whose record was not read** (it adds to amendment 6).
   A runner from before the list could stop while the run it had taken up was the only name of its commit.
   The next one noted nothing then, and the other unfinished runs of the commit stayed for good.
6. **When the newest unknown run ended does not matter for point 3 of amendment 5** (`cicontrol/checkruns.py`, `_FIND`).
   The lookup still left out the runs from more than a minute before the request and then took the newest of the rest.
   So an older red run that ended just now was taken for the lost red one under a newer green one that had ended before.
   Now it takes the newest one first and then compares its time, its phase and its conclusion.
7. **A result the ledger restores is a saved report as well, in every setting of `reports`.**
   The controller keeps the end of a check that ran again or was ordered, and posts it again after a restart.
   That counted as a report of the new start, so an old success went over the failure another controller had reported meanwhile.
   Now it waits until the hub's record is whole for everything from before the start, and then gives way to whatever another controller said since.
   - A check run is another controller's when it is newer than the file knew at the start and this process did not make it.
     A commit status names no author, so the file keeps the state this controller posted last of each name (`posted`); another state is another controller's.
     Where the repository reports statuses only, a status counts before a check run, which is from before the change of the setting.
   - What the other one said is kept in the file as well (`others`) until a new result follows it, so a second restart repeats nothing either.
   - A start nobody finishes is ended without a result: the check run as `cancelled`, a `pending` status with an `error` that says "outdated".
   - `agent/ci` rests on a saved result as soon as one of its checks does: a success of it gives way in the same way.
     A check whose saved success gave way counts there as not passed ("outdated"), and a new order of the check settles it.
   - The comparison with a lost creation's time counts 60 seconds for the clocks, as the hub does: in doubt a saved success gives way and a saved failure is sent.
   - Where the hub keeps no record of the repository nothing can be compared, and the saved report goes out as before.
   - Two cases cannot be told apart: a status of another controller that equals the last one of this controller, and a check the runner joins under its old key within an hour, which counts as a new result.

The order of release stays the one of point 2 of amendment 3: where the App lacks the right "Checks" the hub is released before the runner.
None of the amendments 5, 6 and 7 adds an order of its own, and none takes that one away.
