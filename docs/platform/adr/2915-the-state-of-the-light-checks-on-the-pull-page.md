# ADR-2915: The state of the light checks on the page of the pull request

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26.
It extends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md) to every repository whose light checks the hub starts.
Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) on 2026-12-28: the entry is a check run of the App instead of a commit status.
Below, `pending` reads `queued` while the checks wait and `in_progress` while they run, and `error` reads `cancelled`; a head whose entry is a status from before keeps it as a status.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The hub writes one commit status, `agent/light-checks`, on the head of every open pull request whose light checks it starts.
  It says why the checks wait, that they run, or how they ended, and links the run.
  Nothing that judges the checks of a head reads it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub starts the light checks after Review 1 with `workflow_dispatch`, and GitHub never lists the check runs of such a run among the checks of a pull request (ADR-2111).
  So a page said "All checks have passed" while its checks had not started, ran or were red.
- ADR-2111 let the workflows of this repository report a commit status themselves; other repositories allow their workflows no status outside their release gate.

## Decision

1. The job `prflow.ci_status` (`agent_hub.prflow.cistatus`) writes the commit status `agent/light-checks` every 15 s for the heads whose state changed.
   A commit status and no check run: GitHub lists every status of the head on the page, while a check run an App creates lands in a check suite of its own choice, which GitHub need not show there.
2. It covers every open pull request on the ordinary route of a listed, coordinated repository whose light checks the hub starts, never one from a fork and never a repository whose light checks the platform runs itself.
3. Without a run it is `pending` with the true reason and links the page of the pull request on agent.dfx.swiss; with a run it is `pending` with "runs" and links exactly that run.
   Ended, it is `success` only when the newest run of every light workflow succeeded, `failure` when one failed or ran out of time, and `error` when one was cancelled or ended without a result.
   A run that skipped every job ran nothing, so it decides only for a workflow without any other run on the head.
   Amended on 2026-12-28 (#3639): a start that brought no run and that no other start follows is `error` with the same true words, no longer `pending` for good (`cistatus._over`).
   - That is 15 minutes after the start, since one recovery follows after 10.
     Amended on 2026-12-31 (#4696): in every repository, also where the retries are a person's, because the recovery of a start that brought no run follows there too ([ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) section 5).
     Before, the entry ended there at once after a start that surely began no run, and 10 minutes after any other one.
     Amended on 2026-12-31 (#4863): the exception is DFXswiss/agent while the records do not decide (the switch `records_decide`), since no recovery follows there then and the question `ci_lost` comes 10 minutes after the start (ADR-1661 section 8).
     The 15 minutes until the entry shows the `error` stay the same there; the job writes entries only while the records decide, so without them an entry keeps its last words.
     The recovery needs fresh facts of the head, so it may come later still and then sets the entry back to `pending`.
     A start refused before any request counts the same, also one the provider lastingly refuses while it makes the client of the start, such as `cross_tenant` or `permission_missing` (`cistatus.NO_CLIENT`, #3643).
   - After a start that is planned again (never sent, or refused by GitHub's rate limit) it is 35 minutes without the next one.
     The last refusal by the rate limit is not planned again ([ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md), "A lost start of the light checks"), so the first point holds for it (#3643).
   - After a start that was never sent and that no other one follows, it is `error` once the question `ci_lost` is recorded: "not started: the hub could not send the start" (#3643).
   - A person's hold keeps it `pending`, and a later start or run takes its place.
   - Only a start of the open cycle counts: a pull request reopened at the same head shows that its new start is due (#3643).
   - The entry of a pull request closed or merged without a run becomes `error` 10 minutes after its end ("ended without a run of the light checks").
     A run that reaches the mirror later, within a day after that end, still takes its place, also where only some workflows had none (#3643).
     One on a head pushed over stays as it is, since the page shows only the newest head's entries.
   - Amended on 2026-12-28 (#3667): the entry of a head whose pull request ended or moved on judges its runs as while it was open.
     So whose run it is follows the one rule of decision 5 then as well, and a failed write of the last head, also its first one, is tried again for a day after the end.
     Amended on 2026-12-28 (#3766): that holds as well for an entry GitHub's rate limit refused and for one that found no room in the shared budget before the end.
     The job keeps such a failed turn in `hub.core_head_light.failure`, also for a head without any entry yet.
     Since #3841 the first entry of such a head whose pull request ended without a run is the ending one: `error`, "ended without a run of the light checks".
     An entry that links a run of another commit ends with "ended without a run of the light checks".
     The entries that still wait are read apart from those that ended without a run, and a scan longer than one pass goes on in the next one, so many of the latter never keep a waiting one from its end (`cistatus._past_heads`).
   Amended on 2026-12-27 on the owner's decision (#3276): a head without a clean Review 1, or with a conflict, gets no entry while its own task works on it or the hub still reads or judges it.
   An entry comes only when it waits for something else, read from the state the coordinator keeps of exactly this head:
   - "Review 1 ordered at HH:MM UTC" and "Review 1 runs since HH:MM UTC", or "Review 1 runs" for a review the task started itself;
     since [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) "Review 1 waits for a free device" and "Review 1 was refused by a limit and comes again" for one that does not run yet;
   - "not started: the reason is on agent.dfx.swiss" for a pull request that waits for a person, one no task leads (from five minutes after its opening on, since the link of its task is stored a little later) and one whose task has the coordinator off.
     Since the amendment of 2026-12-27 of [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) (point 7) the hub starts the light checks of a pull request no task leads without a Review 1, so the entry names the state of that start instead, for example "the start is due".
     Without a start to come it says the words above: with a conflict, or when Review 1 found a merge blocker.
     Who waits for whom and the state of a task are no word about the code, so the entry names none of them (#3317); a draft a person holds gets the same words.
     The page of the pull request on agent.dfx.swiss, which the entry links, shows the reason.

   A wait for a person shows only once no session of the task works any more, whether or not the coordinator leads the task (#3297).
   An entry that already says so keeps it during later work while the hub keeps the wait, so it does not change with each turn.
   A task that handed the pull request back runs it itself: alone it gets no entry but that wait, and beside a task that drives the pull request that one decides (#3297).
   GitHub deletes no commit status, so a head that has an entry when its task works on it again keeps one, with true words ("not started: ...") until the next push.
   A head without the entry is neither merged early nor held: no gate, no merge path and no rule reads the entry (decision 6), and a required light check without a run stays missing by itself.
   Review 1 still comes before every light check, except for a pull request no task leads (above).
   Amended on 2026-12-28 (#3780): while the hub refuses a row of the test runs the pull request ignores ([ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)), the entry names the first row, its reason and how many more there are behind its own words, for example "the start is due; ignore_own_task: hub/tasks".
   Two pull requests at the same commit share one entry, so it then counts the rows of both and names the number of the pull request before the row (#3801).
   Such a head gets an entry at once, also before Review 1 and where GitHub lists its runs itself, because no check on the page is red for it and yet nothing merges it.
   The state stays the one of the light checks alone.
4. It belongs to exactly its commit, so a push starts again without an entry.
   No result of the checks is ever carried over; where the hub carries Review 1 to a later head (ADR-1525) the entry says so, and that head still needs its own run.
5. The runs come from the hub's mirror of GitHub's deliveries (ADR-2032), so a run a person starts by hand shows in the same entry, and nothing polls GitHub.
   A head whose light checks all ran for the events of the pull request gets no entry: GitHub lists those runs itself.
   A start names a branch, so one sent for one head may run on the commit the branch is at by then, where it is refused.
   Whose run it is therefore follows one rule for open, ended and pushed-over heads, by the facts of the run alone and never by the pull request the entry names or by other entries (`cistatus.own`):
   - A run no dispatch made, or of which an attempt succeeded, belongs to the commit it is on.
   - Else its title decides where it names a commit, as the light workflows of this repository do; the hub reads it from the stored delivery.
   - Else it belongs to the commit unless a start of another head may have made it: one the hub sent for a pull request of the same branch in the two minutes before the run.
     Then the run is in doubt.

   A run in doubt claims nothing: the entry says neither that the checks failed nor that they passed, it waits for the run or ended without a result, and links the run.
   Only where every possible answer says the same is it told: a start makes one run of a workflow, so the commit's newest run is among the last ones, one more than there are such starts, and all of these ended alike.
   A start that surely started no run (never sent, or refused by GitHub for good or for its rate limit) puts none in doubt; any other failed one may have reached GitHub.
   With several light workflows only one refusal of a start is recorded, so there it is sure only when nothing was sent or GitHub's rate limit refused the whole start.
6. It is no check of the head.
   Auto-merge, the merge executor, the approval gate, the release page and the Ready checks leave it out like `agent/hub`, `hub.core_pull.ci` does not count it, and it moves no `changed_at`.
   The rollup of the mirror (`agent_hub.ghmirror.ci`) does not count it either, so both witnesses of a head's checks still agree and answer without GitHub.
   GitHub itself counts it: its word on the merge says `unstable` while the entry waits or is red.
   The fact `mergeable` of auto-merge and the merge executor therefore also takes `unstable`, only where every other check and status of the head passed (`checks.only_hub_statuses_open`).
   No rule may require it.
7. No feature switch of its own, on the owner's rule; it runs where the switches of the start and of the mirror are on.

## Consequences

- One GitHub request per change of the text, within the budget the hub's writes share ([ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md), `live.PACE`; before: a bound of its own of 60 a minute).
  An entry that finds no room waits and is judged anew by the next pass, so it may come later but is never outdated.
  Since 2026-12-28 (#3766) the entries that say how the checks ended go first, then those that say they run, then those that say why they wait, and of each the one due longest (`cistatus._place`).
  Since #3841 a head keeps its place also while a scan of more rows than one pass reads has not come back to it, for a day at most.
  Before, the order of repositories and numbers decided, so in a busy hour the newest pull requests waited longest.
  A state that another one replaced while it waited costs no request.
  A refusal by GitHub's rate limit is no failure of the head: it uses up no try and lengthens no wait of it.
  It is about five per head from the order of Review 1 on, and none while its task works on it (no text holds a moving value); a failed one is tried again after 30 s, doubled up to 15 min.
  One sent without a usable answer may show on the page, so the job keeps it as posted when it is the first of its head or says "runs", and corrects it later.
- `hub.core_head_light` keeps the last entry of each head; what started a run the job reads from `hub.gh_workflow_run` (`event`, #2801).
- A runner or a command line tool older than this change counts the entry as a check until it is updated: a head whose checks have not passed yet reads as pending there, one whose checks passed reads as before.

## Alternatives

- A status from the workflows of each repository: it says nothing before the run starts, and the rules of other repositories forbid it.
- A check run of the App: see decision 1; chosen on 2026-12-28 ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md)), since a status cannot show that something runs.
- Asking GitHub for the runs of each head: a request per head and minute, while the deliveries already arrive.
