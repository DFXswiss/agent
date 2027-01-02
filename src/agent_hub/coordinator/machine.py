"""The state machine of the working mode `coordinator` (ADR-1417 section 3): a pure function without I/O.

`decide(facts, state, now, make_id, why)` answers the next driver state from the facts the hub holds of the task's pull
request (`Facts`, None while the task has none) and the stored driver state (`State`). A state that carries an order
not delivered yet (`Order.delivered_at` None) is the one job the session is to get next (`agent_hub.notices`).
Without facts the machine stays in `start` with `why`, auto-merge's reason why the hub keeps no pull request of the
task (`State.start_reason`, `State.start_code`) and the failed read behind it (`State.start_read`): a new reason or
code is a new start, a changed failed read alone only updates `State.start_read`; the first observed head and `closed`
clear them.

The order of the steps is today's process of the harness rules, moved unchanged from the model to the hub:

1. A pull request that is no longer open: `closed`; reopened, the machine starts over.
2. A new head starts the head's steps again (the rounds count on; after `asked` they start from zero, the total of the
   pull request does not: "Rounds that do not end" below). Only a reopened or another pull request has a new total.
3. Nothing is decided while the session's turn runs or its job is not delivered yet: a session that pushes in steps is
   never reviewed in the middle of its work. While the hub leads only a turn on this pull request counts ("The hub
   leads" below). After `DELIVERY_BOUND` the job's result counts as its delivery, and a
   session that is gone counts as one whose turn ended ("An unconfirmed job" below; the addendum of 2026-12-21).
4. A conflict GitHub reports for the head: the job `conflict` - while auto-fix (ADR-1088) orders it, the machine
   first waits in `conflict` for `AUTO_FIX_WAIT`, then gives the job, whose wait asks the person after `FIX_WAIT` as
   every fix job's does. With the switch `coordinator_base_merge` (ADR-1469) the job names the files both sides changed,
   and it waits up to `PREPARE_WAIT` in `conflict` for the build that lists them.
4a. A review job needs no fresh read of GitHub (addendum of 2026-12-26). While GitHub's merge state is not current for
   the head (`Facts.mergeable` `unknown`: a push to the head or to the base, and the reader has no fresh answer yet)
   the machine decides from what the hub holds (`_merge_unknown`): the last answer for exactly this head was `clean`
   (`Facts.merge_last`), or there is none and the reader cannot read now (`Facts.unreadable`) - the review is ordered
   at once. Otherwise it waits with the reason `merge_unknown`, at most `MERGE_WAIT`; then the session merges the base
   where the last answer was a conflict (the job `conflict` with the reason `merge_unknown`; evidence run of #2149,
   2026-12-22: a review of a head that conflicted with the moved base), and without an answer the review is ordered. A
   conflict, once known, is point 4 and takes the place of the review. A known state ends the wait at once, also while
   the turn runs (`_merge_known`); a later `unknown` waits anew.
5. Review 1, then Review 2 of the head (the newest comment of each run that names the head): none yet - the job
   `review_1` / `review_2`, which the session starts as a subagent and whose findings it fixes in the same job (a run
   posts its comment only without a defect, as today); no result within `REVIEW_WAIT`, or an invalid record, starts
   the run once more, then `asked`; a record with defects (Review 2, or one a person posted) - the job `fix_review`.
   Where the approval policy names the model of Review 2 for the base, the job names it and the newest Review 2 record
   counts only when it is of that model (`store.reviews_of`: a newest record of another model leaves the head without
   a Review 2, no older one stands in for it, ADR-1153 decision 3); a
   record whose model the reader has not read yet holds the decision (`Facts.review2_unread`).
   Review 2 comes only after the light checks ("Review 2 waits for the light checks" below).
6. Both clean: the checks of the head as auto-merge judges them (`store.checks_of`). `success` - the job `closing` once
   per head, then `done`; while the hub leads and its closing record alone counts (`Facts.records_decide`), `done` at
   once, since that job would hold no work (`store._closing_records` keeps the record), and the job only for a draft
   whose Ready is left to the session (`_ready_left`); `failure` - the job
   `fix_checks`; still pending or none - `checks`, and `asked` after
   `CHECKS_WAIT`, while the hub leads earlier where nothing makes them green by itself ("The hub leads" below). With
   the triage of ADR-1467 (`Facts.rerun`, the switch `coordinator_check_triage`): a failure whose
   red runs the hub may re-run gets the job `rerun` first, once per head (`State.reran`); while the same attempts are
   still red the machine waits up to `RERUN_WAIT`, then - or when the re-run failed again - `fix_checks`. While the
   hub's writer re-runs red checks itself (`Facts.hub_reruns`, ADR-1661 step 5) it alone does: the machine orders no
   job `rerun`, waits as long for that re-run and then orders the fix (`_hub_retries`). Rows of the list of test runs
   the hub refuses (`Facts.refused`, ADR-3374) are such a failure too: the job `fix_checks` names them, and a row
   refused only after the job of the head, or for another reason, gives a new job (one round more). So is a database
   change notice the hub judged and that did not pass (`Facts.notice`, from the kept facts, ADR-3826): the job names
   the step of the missing line (`Order.notice`, `texts.NOTICE_STEP`) by that fact alone, never by the name of a
   repository, and a notice that fails only after the job of the head gives a new job as well.

With the light checks on push of ADR-1478 (`Facts.light`, the switch `coordinator_light_on_push`): the first job
`review_1` of a head names the dispatch of its light checks, after a Review 1 without a defect; a red check of the
head before Review 2 ends the wait for the reviews (`_red`) - while Review 1 has no record yet, its fix job names run 1,
and the session ends its review subagent, which the hub cannot stop. Only the head's first `review_1` job names the
light checks (`State.lit`), and a review whose subagent a `rerun` or `fix_checks` job left running is waited for again
from the start of its wait, never ordered a second time (`State.running`); the job `rerun` names it.

**Review 2 waits for the light checks** (ADR-3478): after a clean Review 1 the machine orders no Review 2 while the
light checks of the head have no result (`_light_open`), queued or running alike, also where a gate holds the head
until they are green (`checks_pending`, not `checks_held`: `store.wait_of`); it waits in `checks` as in point 6, at most
`CHECKS_WAIT`. A red light check gives the job of point 6 instead of Review 2, and so do missing rows of the heavy runs
once every light check passed (`ROWS_OPEN`): the job is then `fix_checks`, which names that reason
(`Order.reason`), since the hub decides by the light workflow's own report, and GitHub shows no check of the rows at all
while a run is open (`agent_hub.automerge.heavyrows`); its step 1c starts the runs, and their rows
make a new head. While nobody has judged the rows yet, the head waits as for a check that runs.
That job is one job per head and counts one round, however often it is offered: when nobody works on it, the same job
comes again with a new ID (`_rested`). When the checks of the head are pending again after a session got it, because
its heavy runs show there or a read failed, the job stays the head's (`_checking`). One no session got yet is withdrawn
as soon as fresh facts say that the head no longer waits for its rows alone (`_rows_over`), and it is not offered again
then either: no heavy run starts before fully green light checks. It comes again, in the same round, once they are
green. Stale facts prove no end: they only hide the job from the device (`hidden`), and it keeps its ID, its time and
its starts, so all its waits go on. The state names the read reason of those facts meanwhile, as `checks` does. Facts
that stay stale for `CHECKS_WAIT` (`State.hidden_since`) end the job like a wait for the checks: `ask` (`_hiding`).
Missing rows never come before Review 1 or the fix of its findings (`_ends_wait`). A Review 2 that has its job keeps it.
Three heads do not wait, because nothing would end the wait: a fork's of which at least one
required light workflow still has no run; one whose checks are held without a red or running one (`checks_held`),
unless its rows are open; and, by review comments, a draft that gets its label `ci` only with the job `review_2`.

Every wait counts from the delivery of the job that started its step (`_began`).

**An unconfirmed job** (second live test of the mode, 2026-12-21: a device went away after it handed a job without
reporting it, and point 3 held the machine for over an hour): a job not confirmed within `DELIVERY_BOUND` - the delivery
bound of the hub's supervision (`agent_hub.supervision.rules`, ADR-1490), reused - no longer holds it silently. When
the head carries the job's result - a review comment of its run posted after the job - that counts as the delivery and
the machine decides on (`_answered`); otherwise the job becomes `overdue` once (`Order.overdue`), which the hub audits
and offers again (`store.step`), and the hub starts a main session for it when the task's newest one has ended
(`store.wake`). The device is told again without an end, 15, 30 and 60 minutes and then every 120 minutes after the time
before (`growing`, `retold`), and a session that rests beside the job for `TAKE_WAIT` is replaced (ADR-3370,
`agent_hub.coordinator.untaken`). A job that waits for the end of the session's turn (`Order.parked`) is offered to
nobody yet, so it is never overdue, and its times begin with that end (`Order.offered`, ADR-4700).

**Silent waits** (item 6b of the second live test, 2026-12-21: the driver sat about 4 hours in `checks` with no reason
recorded): a step that waits without a job names why (`State.wait_reason`, `_waiting`), as `start` does with
`start_reason`. In `checks` it is auto-merge's read reason of facts the hub cannot decide on, with its code and failed
read (`Facts.wait`), else `light_missing`, `checks_held` or `checks_pending`; in `conflict` it is `auto_fix` or
`conflict_list`; after the job `rerun` it is `rerun_pending`; while the session's turn runs it is `turn_open`, and the
step names its own reason again once the turn ended. A new job or step clears it; a new reason or code is a new state.
One job has a reason beside it: the one the facts hide (`State.hidden_since`).

**A branch in a fork** (#2927 of DFXswiss/agent, 2026-12-27): the hub starts no light checks for a fork's head
(`agent_hub.prflow.plan`: its workflow files would run with this repository's secrets), so waiting `CHECKS_WAIT` for
them and then giving the job `ask` ends nothing: every commit of the session stays in the fork. While a light workflow
of such a head has no run, `checks` names `fork_head`, without a job; the page of the pull request says so. While the
hub leads, that lasts at most `LIGHT_WAIT`; then the reason is `person_merge`, because only a person may start these
checks or move the change into the repository (`_fork_ends`). Neither reason counts a check as passed.
The state keeps that wait (`State.fork_wait`), so a pass whose facts cannot be read neither ends it nor asks.
Once every light workflow has a run, the wait for the checks and its `CHECKS_WAIT` begin then, not with the step.
The job for the rows of the heavy runs proves such runs, so its order ends the fork's wait too (`_order`).

**A review that runs or ended** (test (a) of 2026-12-23, task #2633 on DFXswiss/agent#2204): the hub reads the task's
subagent sessions (`Facts.helpers_read`); while the hub leads only the reviews of this pull request and the state
changes on it count, not the task's other work (`store.work_on`). A delivered review job whose run has no result while
no subagent of the task runs, no operation of the task is pending (`Facts.operating`: a `test.run` of the
review, for example) and `REVIEW_IDLE` passed since the job's delivery and since the newest state change of a
subagent - its turn ended without an answer, or no subagent was started at all - starts the run once more as its
`REVIEW_WAIT` would (`_run_ended`), then asks; before, such a run waited 4 hours. A pending operation keeps the run
open, still bounded by `REVIEW_WAIT`. The first job of a review run waits with the reason `review_running` while a
subagent created since the step began still runs, or, while the hub leads, a review the session started itself since the
newest push (`_own_review`), at most `REVIEW_WAIT` (`_review_running`), which counts from that review's own start while
the hub leads (`_held_from`), so a review started on another order is not started twice. A defect fixed without a new
head (only in the pull request's text) is reviewed again the same way: the review job tells the session to give its
subagent the run once more, or a new one when the hub ended it (`texts.REVIEW_LOOP`, `agent_hub.sessions.finished`),
and a run that ends without a result is started again.
While the hub leads (ADR-4700), a review that has no device yet is named `review_waits_device` and holds both its first
job and a second start, and `REVIEW_WAIT` counts from its first turn (`_run_from`); one the session started itself holds
the first job for `REVIEW_WAIT` at most while it waits (`store.Subagent.unread_until`); a review whose subagent a limit
refused (`Facts.review_refused`) is ordered again after a growing time, named `review_refused` until then, and counts as
no try. An operation of the task that has not ended keeps that run open too, but the name says what is so: no review
runs (`_none_runs`). A Review 1 left over after its result holds nothing of Review 2, also while it waits
(`_waits_device`).

**An interrupted job** (test (c) of 2026-12-23): a step's own job that was delivered to a session that is gone
(`Facts.gone`) without its result on the head is offered again - the same kind, run and facts as a new, undelivered job
(`_interrupted`, kinds `REOFFER_KINDS`, at most `REOFFERS` times) - so `store.wake` starts a main session for exactly
that job within the driver's interval, instead of the next job the facts would give.
While the hub leads (ADR-4700 point 10) the same holds for a job whose session another main session took the place of
(`Facts.lost`): that one is not gone, but it never got the job. It has `REVIEW_IDLE` of its first turn to go on with
the work it took over (`Facts.lost_at`), and before that turn all the time of its start (`Facts.starting`), within the
longest wait of the step. Until then the job is left to it (`_left`): nothing orders it again, however often it was
offered, and no other job takes its place that would not take it from a session at work: neither the job for the other
cause of a red head (`_red`) nor `fix_checks` in place of a `rerun` (`_rerun_left`). What the job does not name yet,
such as a conflict or a row refused since, is ordered at once, as beside a session at work. Work of the task that
cannot be for the job holds nothing. A job `rerun` is offered again only for the runs the hub still reads as red at the
attempt it names: GitHub starts the newest attempt once more, so an offer without that proof could start a third one.
One no session got yet is hidden while the facts do not prove that (`hidden`, `_rerun_hidden`), and for one offered
again only facts from after that offer do, or ones built `RERUN_WAIT` after it (`proves`). That only delays it, by
`CHECKS_WAIT` at most: then it is on offer without that proof (`Order.unproven`).
It ends once their retry has shown or the head can have none any more, as another check is red beside them, also before
a session got it or confirmed it (`_rerun_over`, `_renewed`). While nobody knows the red attempts it waits for them, at
most `CHECKS_WAIT` after its delivery, and no review and no other job takes its place (`_rerun_left`, `_rerun_held`).
Only what brings a new head anyway goes first: a conflict, a review with defects, migrations that no longer fit. Checks
nothing makes green by itself (`_stuck`) end that wait too. A lost job `rerun` that such checks moved on to another
step is offered from there once the same attempt is red again, before `fix_checks` takes its place (`_rerun_again`). A
lost job `fix_checks` for a light check alone is not offered again once every light check passed (`_checks_passed`), and
one offered again before is withdrawn then. What ends, hides or shows a job no session got is one list (`_undelivered`).

**A job nobody works on** (ADR-3364, while the hub leads): a delivered fix, conflict or ask job (`REST_KINDS`) whose
head did not change while nobody works on the pull request - the session's turn ended, and no subagent, operation or
check run of it runs, nor work the job began that wrote no head yet (`_idle`, `Facts.may_work`) - is ordered again,
first after `REVIEW_IDLE`, then after twice the time, at most `FIX_WAIT`, without an end (`_rested`), and at the latest
`CHECKS_WAIT` after its delivery, whatever still counts as work. Only a job whose session's turn on this pull
request runs waits longer; a job of another pull request does not hold it (ADR-3486). So none of them ends in the job
`ask` for a missing head, and `asked` is no last step: when what its job came for is there by now the head's steps go on
(`_cause_over`).

**A finished pull request** (ADR-3371, while the hub leads): the step `done` waits for the hub's own Ready and merge,
and reads what keeps the hub from them (`Facts.hold`, `agent_hub.coordinator.finish`). What a session can remove
(`JOB_HOLDS`) is ordered at once as a job `ask` with that reason (`_finished`): also a link whose merge the hub stopped
at this head (`MERGE_STOPPED`), and, for the newest pull request of them the hub leads that can finish, a ring of pull
requests that name each other as earlier ones (`MERGE_RING`), which no merge would ever end. What only a person ends
(`PERSON_HOLDS`) is the wait `person_merge`, an earlier pull request that is still open the wait `earlier_open`, a
head that adds nothing to its base the wait `no_change_yet`, and the quiet time of a link (`QUIET_TIME`) stays
`merge_pending`. When nothing holds it, the hub has `HUB_WAIT` for its own step from the finish and from the end of the
head's newest check run and merge request; a check run or a merge request that goes on (`Facts.merging`) holds that
hour, and both together at most `CHECKS_WAIT`; then the session gets the job `ask` with the reason `not_merged`, which
names the merge request and its reason (`Order.code`). A merge request that starts within those `CHECKS_WAIT` takes back
the job no session got yet (`_merges_again`), also when it ended before the next pass, and they go on from where they
began. The same holds while the hub cannot
read what holds it (ADR-3398). A draft whose hold keeps only the hub's own Ready from it (`Facts.session_ready`) gets
the job `closing` once, whose session requests Ready itself (`_ready_left`, ADR-1905).
While the facts of the finished head are only stale (`Facts.checks_stale`: a push to the base) it stays `done` with
their read reason, and that time is none of the hub's hour, whatever starts it (`State.stale_since`,
`State.stale_spans`); facts that stay stale for
`CHECKS_WAIT` end in the job `ask` as in `checks`. Only the reviewer takes back a request for changes, so that job comes
once per request (`Facts.requests`, `State.changes`: from the moment a session got it), again at most `REOFFERS` times;
then a person's step is what is left. A job no session got yet is withdrawn once its cause is over (`_cause_over`).

Auto-fix (ADR-1088) has `AUTO_FIX_WAIT` for a conflict; then the session gets the conflict job (point 4).

**A head without change** (live run of 2026-12-22, task #2407: `review_1` of the signed empty start commit of
DFXswiss/agent#2041 at `09f9515` and #2144 at `0367779`): a head whose diff against its merge base with the base branch
is empty - the reader's count of the pull request's changed files is 0 for exactly that head (`Facts.unchanged`) -
gets no job: a review would judge nothing and the first real commit voids it, and no check job either. The step stays
`observe` with the reason `no_change_yet`, before the conflict, the reviews and the checks; a new head with a change
starts the steps as before. While the reader has not counted the changed files of a newly observed head yet
(`Facts.change_read` false; the webhook hand-off moves the head before the reader's read of it, and the reader keeps no
count of an answer whose merge state GitHub had not computed, `pulls.store.changed_files_of`), the head waits at
most `CARRY_WAIT` for the count, without a reason, as for a carry-over judgement; after it the steps decide as before.
Only `observe` waits so: a head that got a job keeps it.

A job that fixes something counts one round; the round after `ROUNDS` gives the job `ask` instead. A fix job after which
no new head comes within `FIX_WAIT` gives it too, but not while work on the pull request goes on (`_unpushed`): an
operation or a subagent of the task, or a check run of the head (`Facts.checking`) - a run that produces what the
session pushes is no missing head -, nor within `DELIVERY_BOUND` after its end, at most `CHECKS_WAIT` in all. While the
hub leads, such a job is ordered again instead ("A job nobody works on"). Every number is a constant of version 1
(ADR-1417 section 4).

**Rounds that do not end** (ADR-4718). A review job tells the session to repair what the review found and to push, so
the new head often comes without a job that counts a round. While the hub leads, a head that replaces one whose newest
Review 1 or Review 2 found defects counts a round as well, once per head and whoever pushed it (`_observed`) - in
`State.total` alone, which counts the rounds of the whole pull request and survives the job `ask`. `State.rounds`, whose
bound gives that job, counts as before: a head that converged after many such rounds gets the job for its conflict, its
red check or its rows, never `ask` in their place. A head that replaces one whose job for migrations a session got
counts in the total the same way (`_migrated`): that job counts no round itself, and the base may move on with each
repair. From `ROUNDS` rounds in all on the state names it
(`State.repeats`), and the first Review 1 of each further head waits with the reason `rounds_pause` for a growing time
after the head came (`_paused`, `State.arrived`). The third time a job nobody finished comes again is named the same
way. Neither asks a person, and neither ever stops the pull request. The pause holds that review and the job for
migrations in its place alone (`_judged`), never a conflict, and a head that waits in the queue of the heavy runs or
for its red base counts no round there (ADR-4700, point 9).

**The job `ask` asks nobody** (ADR-2911): wherever this module says that the machine asks the person, it gives the job
`ask`, whose session finds the cause and repairs it itself (`texts._ask`).

**Carry-over** (ADR-1468, switch `coordinator_review_carry`): while the switch is on (`Facts.carry_on`), a run without
a review comment of the head counts the hub's judgement `carried` of that run (`State.carry`, written by
`agent_hub.coordinator.carry`) as its review - the
comment of the older head whose own diff the hub proved the same (`Review.carried_from`). While the switch is on and an
older clean review of a run could carry (`Facts.carriable`), a newly observed head waits at most `CARRY_WAIT` for the
judgement before the run's job is given. A carried Review 1 starts no light checks of the head (ADR-902 dispatches them
on a Review 1 comment of the head): when they have no run `LIGHT_WAIT` after the judgement (`Facts.light_ran`), the head
gets its own Review 1 (`State.own_review1`). A review comment of the head always wins over a carried one. A private
repository carries nothing: its full suite and local CI report wait for a Review 1 comment of the head (ADR-655). While
the review records decide `Facts.carry_on` is false and none of this happens: the next paragraph names what counts then.

**A review that stays valid** (ADR-2930): while the review records decide, the hub carries the clean Review 1 and Review
2 of an earlier head over to a head that only takes the base branch in or changes only CSV files (ADR-3588,
`agent_hub.pulls.review_carry`). The carried
record is a review of the head here (`Facts.review1`, `Facts.review2`), in a private repository as well, and its Review
1 starts the light checks as the record of a review does. Until the comparison is done (`Facts.comparing`) a newly
observed head waits at most `CARRY_WAIT` before the run's job is given. A head that changes only approved screenshot
baselines keeps its clean reviews as well (ADR-1525, `store.review_rows`), by the rule the merge reads; such a Review 1
is no record of the head, so it counts here only once the light checks of the head have a run. A build that could not
read the workflow runs does not say so and hides none: its checks are no `success`, so the head only waits for the next.

**Scoped Review 1** (ADR-1476, switch `coordinator_review1_scope`): from the second round on - an earlier head has a
clean Review 1 (`Facts.scopable`) - the hub writes the scope of Review 1 of the head (`State.scope`, written by
`agent_hub.coordinator.scope`): the interdiff since the last reviewed head, the touched files and the earlier review
comments with findings. A newly observed head waits for it as for a carry-over judgement (`CARRY_WAIT`), and the job
`review_1` carries a `scoped` scope (`Order.scope`); a `full` scope, none, or the switch off gives today's job. Review 2
never gets a scope: it reviews the whole diff, but for the reduced review below. While the records decide no job
carries a scope and none is waited for: a later head is offered the reduced review below, or one of its conditions is
not proved and the full review is mandatory, so a scoped Review 1 is left to the review comments.

**Reduced review of a conflict resolution** (ADR-3099): while the records decide, a review job of either run names the
last head with a clean record of that run (`Facts.reviewed`, `Order.reviewed`). The session then classes the head with
`agent a38 review-scope --records --run <run>`, and a head that only merged the base since gets a review of the conflict
resolutions; every other head, and one whose class cannot be told, gets the job's own prompt, which is always the one
of the whole diff. The head is named, with the base commit it was reviewed against and the proved tip of the base, only
while the base is that one, was not rewritten since and nobody requests changes. A job no session has yet and one
offered again name in each pass what the facts prove then (`_renewed`): one that is not proved at its delivery is the
full review, and a delivered job never changes. Such a review job from before the records decided is dropped instead
(`outdated`): no session gets it, and the head's steps start again with Review 1. While the hub has not read a change
request, or only the tip of the base is not proved (`Facts.reviewed_unread`), the job of a run waits at most
`CARRY_WAIT` for it - Review 1 from the observation of the head, Review 2 from its Review 1 - and is the full review
after that, or at once while the hub cannot read (`Facts.unreadable`).

**The hub's own writes** (owner decision of 2026-12-21, ADR-1316 D-1 as extended, ADR-1417 section 6): while the hub's
writer can write for the task's organization (`Facts.hub_writes`, `writes.writes_for`), the label `ci` of a draft before
Review 2 and the closing comment of a finished head are no step of a job any more: the machine records them as the
hub's own writes of the head (`State.writes`, kinds `WRITE_KINDS`), once per head and kind, and the job says that the
hub makes them (`Order.hub`); `agent_hub.coordinator.writes` carries them out as the hub's coordination executor. A
review comment the hub posts for a review run is recorded by `writes.record_review` from the reviewer's facts (T2's
seam). Without the writer the jobs are those of ADR-1417. A label, closing comment or review comment the hub could not
write (an outcome other than `done` and `stale`) is given back to the session once, as the job `write_back`
(`_given_back`; a review comment's job carries its write, `Order.write`, whose record the job text rebuilds) - except a
comment whose outcome is `unclear`, which may be on GitHub already and is never posted twice. In a fixing, conflict,
re-run or ask step (`HELD_STEPS`) the give-back waits until the step ends, because that step's job is never replaced; a
fix's new head drops the write and records its own. A claimed write
whose outcome was never recorded is ended `unclear:no_outcome` after `CLAIM_WAIT` (`_settled`). A new head starts a
new state and drops every write of the old one, claimed or not; the history of the mode's row keeps them.

**The hub leads** (addendum of 2026-12-24, the owner's order; `Facts.leads`, the workgroup's setting `hubleads`; off,
every decision is the one above):

- The first job of a finished head is `review_1`, at once (ADR-3486): no job comes before it, and no test run, check or
  test VM holds it. Only the head's own author does: the main session while its turn runs and it wrote this pull request
  last (`Facts.turn_ended`), or a subagent that wrote it (`Facts.writing`, the reason `work_running`). An author that
  itself waits for a test run or the checks of the pushed head (`Facts.testing`) has finished it, and so has a main
  session that wrote no head for `OWN_TURN_WAIT` (`Facts.wrote_at`) while no subagent without a push may build it
  (`Facts.building`), and each that pushed nothing for `AUTHOR_WAIT`.
  Work of the task for another pull request, and work the hub can tie to none, never
  holds it (`store.work_on`), but for a review the session started itself (`Facts.own_review_since`, `_beside`). A
  stored job `quick_checks` of before is dropped, or counts as done once it was delivered.
- The jobs of a task's pull requests are given side by side (`store._one_job`), each at once, also while the session's
  turn runs on another one. A job that writes the head waits for the end of the session's own turn on this pull request
  (`Order.parked`); a review never does.
- One conflict is ordered once: a head whose conflict got its job gets no second one beside it, neither here nor from
  auto-fix (`State.conflict_given`, `conflict_ordered`), whatever its label, its merge state in between or the machine's
  question say since; only the job itself comes again when nobody works on it ("A job nobody works on"). And while an
  order auto-fix gave before still stands (`Facts.fix_open`) the machine waits for it (`_repaired`).
- A conflict takes the place of the head's own job no session got yet (`_overtakes`, `_withdrawn`).
- A conflict is ordered as soon as it is known: without the wait for auto-fix or for the list of files, also while the
  session's turn runs and after the machine asked the person for a reason a new head settles (`_urgent`, `_asked_out`).
  Review 2 of a head with a clean Review 1 and green light checks is ordered while the turn runs, too: the session has
  nothing to push to that head (DFXswiss/agent#2488 stood still for hours that way).
- A red light check of the head ends the wait for Review 1 also without the light checks on push (`_ends_wait`).
- A light run that only its time limit, or a proven failure of a runner or of GitHub, ended (`Facts.timed_out`) is
  started once more by the hub after a clean Review 1 (`agent_hub.prflow.plan`): the machine waits `RERUN_WAIT` for it
  before it orders a fix (`State.limited`). One that still ran at that start and is lost later gets its own start, and
  the machine waits for it once more (`Facts.first_loss`, `_second_start`). The wait never ends before the planner's own
  wait for its newest start (`Facts.restart_until`, `_second_end`).
- One pull request of a task runs its heavy runs at a time (`agent_hub.coordinator.heavyqueue`): the job for their rows
  is given to the pull request nearest to its merge (`distance`), the others wait in `checks` with the reason
  `heavy_queue` and their place (`State.queue_place`), and no time of a job counts before its turn.
- Migrations that no longer fit the tip of the base (`Facts.unfit`) are ordered at once, before the review the head
  lacks (`_unfit`): their repair is a new head, whose reviews start again. Only the pause after many rounds holds it.
- A head whose every red check is red at the tip of its base too waits with the reason `base_red` and no job
  (`_on_red_base`, `Facts.base_checks`), at most `CHECKS_WAIT` in all per head (`State.base_used`); its Review 1 and the
  job for the findings go on. A new tip without a result yet leaves what the hub last knew (`State.base_names`). Once
  the base is green the job `fix_checks` comes, whose first step takes the base in. After the bound that job comes as
  well: the red check of the pull request that repairs the base may be its own.
- The wait for the checks has one deadline per head: `CHECKS_WAIT` counts from the first time the head waited for them
  (`State.checks_since`), not anew with every return to the step; a wait for a red base in between is none for the
  checks, so it moves that deadline by its time (`_base_over`). The wait of a lost job `rerun` for them is one, from
  the delivery of that job at the latest (`_rerun_held`). It is not cut short by a deadline that began before it: the
  head would lose its one retry to a single pass with stale facts. Once it ends, no second six hours follow. One no
  session got waits from the pass that hid it and is on offer after that (`_rerun_hidden`). Where nothing makes the
  checks green by itself
  (`_stuck`: `checks_held`, or light checks without a run) the job `ask` comes after `LIGHT_WAIT`
  (`State.stuck_since`), counted for missing light checks from the hub's newest start of them (`Facts.light_tried`),
  and at once when the planner's recovery was lost as well (`Facts.light_lost`). Once a check runs, that job is over
  (`_cause_over`).
- A pull request that waits for a person (`Facts.held`) gets every job before Ready and the merge; only those two wait
  for the person (ADR-3398): the finished head rests in `done` with the reason `person_wait`.
- Every wait has a named reason (`_named`): the turn, a review, a fix, the person, Ready, the merge. A wait without one
  is an error after `SILENT_AFTER` (`SILENT`, `State.silent_since`), which `store.step` logs and audits.
- A late start is an error (`_lateness`, addendum of 2026-12-26): a head without its review job that waits only for the
  hub's own knowledge (`LATE_WAITS`), or whose light checks have no run after its clean Review 1 - where the platform
  runs them itself: have not begun, or stopped (`Facts.light_absent`) - for more than `LATE_AFTER`. `State.late` names
  the cause, `store.step` logs and audits it once, and the pull request page and the task show it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.supervision.rules import DELIVERY_BOUND

from . import light

START, OBSERVE, REVIEW_1, REVIEW_2, FIXING, CONFLICT = "start", "observe", "review_1", "review_2", "fixing", "conflict"
CHECKS, CLOSING, DONE, ASKED, CLOSED, RERUN = "checks", "closing", "done", "asked", "closed", "rerun"
HANDED_BACK = "handed_back"
"""The step of a pull request the hub handed back to the session (`store.hand_backs`, the addendum "The hand-back"):
the machine never decides it."""
QUICK = "quick_checks"
"""The step and the job before Review 1 until ADR-3486: never ordered any more, only read in a stored state."""
STEPS = (
    START,
    OBSERVE,
    QUICK,
    REVIEW_1,
    REVIEW_2,
    FIXING,
    CONFLICT,
    CHECKS,
    RERUN,
    CLOSING,
    DONE,
    ASKED,
    CLOSED,
    HANDED_BACK,
)
FIX_REVIEW, FIX_CHECKS, ASK, WRITE_BACK, HAND_BACK = "fix_review", "fix_checks", "ask", "write_back", "hand_back"
KINDS = (QUICK, REVIEW_1, REVIEW_2, FIX_REVIEW, FIX_CHECKS, RERUN, CONFLICT, CLOSING, ASK, WRITE_BACK, HAND_BACK)
"""The kinds of job (`Order.kind`); `hand_back` is the store's own, once per pull request the machine gives no job
(`store.hand_backs`)."""
STEP_OF = {
    QUICK: QUICK,
    REVIEW_1: REVIEW_1,
    REVIEW_2: REVIEW_2,
    FIX_REVIEW: FIXING,
    FIX_CHECKS: FIXING,
    RERUN: RERUN,
    CONFLICT: CONFLICT,
    CLOSING: CLOSING,
    ASK: ASKED,
    HAND_BACK: HANDED_BACK,
}
ROUNDS_REASON, NO_VERDICT, NO_PUSH, CHECKS_REASON = "rounds", "no_verdict", "no_push", "checks"
PR_TEXT, SUMMARY_MISSING, MIGRATIONS = "pr_text", "summary_missing", "migrations"
CHANGES_REQUESTED, NOT_MERGED = "changes_requested", "not_merged"
SESSION_HOLDS = (PR_TEXT, SUMMARY_MISSING, MIGRATIONS, CHANGES_REQUESTED)
"""What holds a finished head that a session can remove (`agent_hub.automerge.conditions.SESSION_ENDS`)."""
MERGE_RING, MERGE_STOPPED = "merge_order_ring", "merge_stopped"
"""What auto-merge does not name as a hold of the head itself (`agent_hub.coordinator.finish`): its line `Merge order`
is part of a ring of open pull requests, and the hub stopped the merge of its link at this head after refusals."""
JOB_HOLDS = (*SESSION_HOLDS, MERGE_RING, MERGE_STOPPED)
"""Every hold of a finished head that is a job for the session at once (`_finished`)."""
UNNAMED = 0
"""The request for changes whose review the facts do not name (`Facts.requests`)."""
REASONS = (ROUNDS_REASON, NO_VERDICT, NO_PUSH, CHECKS_REASON, *JOB_HOLDS, NOT_MERGED)
"""Why the machine stopped at the head (`Order.reason` of the job `ask`); from `SESSION_HOLDS` on that of a finished one
(module docstring, "A finished pull request"). A job `fix_checks` for the rows of the heavy runs names `ROWS_OPEN`."""
PERSON_HOLDS = frozenset(
    {
        "not_admin",
        "not_eligible",
        "fork",
        "release_base",
        "base_not_allowed",
        "draft_hold",
        "protected_path",
        "rules_mixed",
        "rules_release",
        "files_unread",
        "merge_method",
        "approvals",
        "named_checks",
        "set_off",
        "no_merge_account",
        "frozen",
        "constraints_unjudged",
        "executor_unavailable",
    }
)
"""What holds a finished head that only a person ends (`agent_hub.coordinator.finish`): auto-merge's reasons, a link a
person set `off`, a workgroup without a merge account, and what keeps every merge from the hub's executor."""
QUIET_TIME = "quiet_time"
"""The quiet time a person set for a link: it ends by itself, and a new head would start it again, so no job comes for
it and the hub's own time starts after it."""
NO_DEFECT, DEFECTS, INVALID = "no_defect", "defects", "invalid"
CHECKS_PENDING, CHECKS_HELD, LIGHT_MISSING = "checks_pending", "checks_held", "light_missing"
ROWS_OPEN = "rows_open"
"""`Facts.ci` of a head whose every light check passed while a heavy run has no row yet or its check of the rows is red
(`agent_hub.automerge.rules.checks.HEAVY_ROWS`, ADR-3478)."""
FORK_HEAD = "fork_head"
AUTO_FIX, CONFLICT_LIST, RERUN_PENDING, TURN_OPEN = "auto_fix", "conflict_list", "rerun_pending", "turn_open"
NO_CHANGE_YET = "no_change_yet"
MERGE_UNKNOWN = "merge_unknown"
REVIEW_RUNNING = "review_running"
QUICK_RUNNING, WORK_RUNNING, FIX_RUNNING, OTHER_JOB = "quick_running", "work_running", "fix_running", "other_job"
PERSON_ASKED, PERSON_WAIT, READY_PENDING = "person_asked", "person_wait", "ready_pending"
MERGE_PENDING, CHANGE_UNREAD, CARRY_PENDING = "merge_pending", "change_unread", "carry_pending"
REVIEW2_UNREAD, SILENT = "review2_unread", "silent"
PERSON_MERGE, EARLIER_OPEN = "person_merge", "earlier_open"
HEAVY_QUEUE, BASE_RED = "heavy_queue", "base_red"
MANY_ROUNDS, JOB_AGAIN, ROUNDS_PAUSE = "many_rounds", "job_again", "rounds_pause"
REPEATS = (MANY_ROUNDS, JOB_AGAIN)
"""What repeats without an end (`State.repeats`, module docstring, "Rounds that do not end"): the rounds of the pull
request, or the job of the head."""
SESSION_ASKED, REVIEW_WAITS_DEVICE = "session_asked", "review_waits_device"
REVIEW_REFUSED = "review_refused"
PARKED, TURN_HUNG = "parked", "turn_hung"
SESSION_BUSY, SESSION_PAUSED, SESSION_UPDATING = "session_busy", "session_paused", "session_updating"
SESSION_OFFLINE, NO_DEVICE = "session_offline", "no_device"
TAKE_HOLDS = (SESSION_BUSY, SESSION_PAUSED, SESSION_UPDATING, SESSION_OFFLINE, NO_DEVICE)
"""What keeps a session that does not take its job from being replaced (`Order.held`, `untaken`): its turn or an
operation of its own runs, it is paused (a model quota, the credit or the budget), its device gets a new runner, its
device is offline or came back just now, no device can take the next session."""
JOB_REASONS = (PARKED, TURN_HUNG, *TAKE_HOLDS)
"""The reasons of a job no session got yet that only a hub that leads or `untaken` names, each in an audit row with the
job (`store._rows`): `parked` - it waits for the end of the session's turn (`Order.parked`); `turn_hung` - the hub
replaced a session whose turn showed no sign of work for `FIX_WAIT` (`store.hung`); and `TAKE_HOLDS`."""
NAMED = (
    QUICK_RUNNING,
    WORK_RUNNING,
    FIX_RUNNING,
    OTHER_JOB,
    PERSON_ASKED,
    PERSON_WAIT,
    READY_PENDING,
    MERGE_PENDING,
    CHANGE_UNREAD,
    CARRY_PENDING,
    REVIEW2_UNREAD,
    SILENT,
    PERSON_MERGE,
    EARLIER_OPEN,
    HEAVY_QUEUE,
    BASE_RED,
    SESSION_ASKED,
    REVIEW_WAITS_DEVICE,
    REVIEW_REFUSED,
    ROUNDS_PAUSE,
)
"""The reasons of a wait only a hub that leads names (module docstring, "The hub leads"; `_named` derives them anew in
every decision): `quick_running` - the job `quick_checks` of before ADR-3486 (only in the audit); `work_running` - a
subagent that writes the head before its first job or, also without `leads`, work on it after a fix job's `FIX_WAIT`
(`_unpushed`); `fix_running` - a delivered fix or conflict job whose new head has not come; and only for a `hand_back`:
`other_job` - another pull request of the task has the task's one job (`store._one_job`); `session_asked` - a session
has the job `ask` (`person_asked` in states and rows of before ADR-4700, which nothing names any more);
`review_waits_device` - the review subagent waits for a device (`Facts.review_waits`); `review_refused` - a limit
refused the review subagent and the job comes again (`Facts.review_refused`); `person_wait` - a finished head
that waits for a person (`Facts.held`); `ready_pending`, `merge_pending` - a finished head that is still a draft, or not
merged yet; `change_unread` - the reader has not counted the head's changed files;
`carry_pending` - the judgement of a carry-over or the scope; `review2_unread` - the model of the head's Review 2 is not
read; `silent` - no reason for `SILENT_AFTER`, an error; `person_merge` - a finished head only a person makes Ready or
merges (`PERSON_HOLDS`), or in `checks` a fork's head of which at least one required light workflow
still has no run after `LIGHT_WAIT` (`_fork_ends`); `earlier_open` - a finished head whose line `Merge order` names an
open pull request;
`heavy_queue` - another pull request of the task has the job for the rows of its heavy runs; `base_red` - every red
check of the head is red at the tip of its base as well; `rounds_pause` - the growing time before the next Review 1 of a
pull request with many rounds (`_paused`)."""
SILENT_AFTER = timedelta(minutes=2)
"""How long a wait may go without a named reason before it is an error (the owner's order of 2026-12-24)."""
CLEAN, UNKNOWN = "clean", "unknown"
"""GitHub's merge state of the head without a conflict, and a merge state that is not current (`Facts.mergeable`)."""
LATE_WAITS = frozenset({MERGE_UNKNOWN, CHANGE_UNREAD, CARRY_PENDING, REVIEW2_UNREAD, SILENT})
"""The waits before a review job for something the hub itself is to know: nobody works on the head meanwhile, so they
count to the late start (`_lateness`). A turn, a job, a person or a review that runs is work and counts nothing."""
LATE_CAUSES = tuple(sorted({*LATE_WAITS, LIGHT_MISSING}))
"""Why a start is late (`State.late`)."""
LATE_AFTER = DELIVERY_BOUND
"""How long a finished head may go without its review job, or without a run of its light checks after its clean
Review 1, before it is an error: the delivery bound of the hub's supervision (ADR-1490), after which nothing else holds
the machine silently either (`MERGE_WAIT`), as long as `LIGHT_WAIT`, and longer than each bounded wait alone
(`CARRY_WAIT`), so only waits that add up or never end are late."""
WAITS = (
    CHECKS_PENDING,
    CHECKS_HELD,
    LIGHT_MISSING,
    FORK_HEAD,
    AUTO_FIX,
    CONFLICT_LIST,
    RERUN_PENDING,
    TURN_OPEN,
    NO_CHANGE_YET,
    MERGE_UNKNOWN,
    REVIEW_RUNNING,
    *NAMED,
)
"""Why the machine waits in a step without a job (`State.wait_reason`, module docstring "Silent waits"), besides
auto-merge's read reasons of facts it cannot decide on (`store.start_reason_of`): `checks_pending` - the checks of the
head still run or have not started; `checks_held` - no check of the head is red, yet the checks are not green (a failed
A38 verdict status, a skipped or neutral run, the gate's hold), so nothing turns green by itself; `light_missing` - a
light workflow the lifecycle requires has no run on the head; `fork_head` - the same for a branch in a fork, whose light
checks the hub never starts (module docstring, "A branch in a fork"); `auto_fix` - auto-fix (ADR-1088) orders the fix of
the conflict; `conflict_list` - the hub's list of the files of both sides is not built yet (ADR-1469); `rerun_pending` -
the re-run of the job `rerun` has not shown yet (ADR-1467); `turn_open` - the session's turn runs, so the machine
decides nothing (point 3) and the reason of the wait before it may no longer hold; `no_change_yet` - the head adds
nothing to its base (module docstring, "A head without change"), so `observe` waits for the session's first change,
and `done` names it as what keeps the hub from the merge;
`merge_unknown` - GitHub's merge state of the head is not current (`Facts.mergeable` `unknown`) and the hub holds no
answer to order the review on, for at most `MERGE_WAIT` (module docstring, point 4a);
`review_running` - a subagent of the task started after the step began still runs, or a review the session started
itself since the newest push (`_own_review`), so the first job of a review run waits for its result instead of starting
the run a second time, for at most `REVIEW_WAIT` (module docstring, "A review that runs or ended")."""
ROUNDS = 10
"""How many rounds the machine orders before the job `ask` (`State.rounds`), and from how many in all (`State.total`) a
pull request counts as one that does not converge (`_repeats`)."""
AGAIN_SHOWN = 3
"""From which time on a job that comes again without a result is named (`JOB_AGAIN`): `REOFFERS` times are the normal
way of a session that ended."""
REVIEW_TRIES = 2
REVIEW_WAIT = timedelta(hours=4)
FIX_WAIT = timedelta(hours=2)
AUTHOR_WAIT = 4 * DELIVERY_BOUND
"""How long the author of a head may work on without a new push before the head counts as finished and gets its Review 1
(module docstring, "The hub leads"): one hour, the time ADR-1517 leaves between two orders of a head."""
OWN_TURN_WAIT = timedelta(minutes=10)
"""How long the main session's own turn on a pushed head holds its Review 1 after the head came and after the session's
newest operation that writes a head (`Facts.wrote_at`), within `AUTHOR_WAIT` in all. The turn alone says nothing: the
session may go on in it with other work. It is shorter than `DELIVERY_BOUND` after the push, when a session whose
finished head got no job may start Review 1 itself (topic `mode-coordinator`), so the hub's job comes first."""
CHECKS_WAIT = timedelta(hours=6)
CARRIED, CHANGED, UNPROVEN = "carried", "changed", "unproven"
OUTCOMES = (CARRIED, CHANGED, UNPROVEN)
"""The hub's judgements of a run's carry-over (`Carry.outcome`, ADR-1468)."""
TREE, PATCH_ID = "tree", "patch_id"
EVIDENCE = (TREE, PATCH_ID)
"""What proved a carried run's own diff the same: the identical tree, or the identical patch-id of the own diff."""
CARRY_WAIT = timedelta(minutes=10)
LIGHT_WAIT = timedelta(minutes=15)
MERGE_WAIT = DELIVERY_BOUND
"""How long the machine waits with `merge_unknown` for GitHub's merge state of the head before it goes on without it
(point 4a): the delivery bound of the hub's supervision (ADR-1490), the bound after which a job may no longer hold
the machine silently either."""
PREPARE_WAIT = timedelta(minutes=10)
"""How long a conflict job waits for the hub's list of the files of both sides (ADR-1469); then it goes without."""
REVIEW_IDLE = DELIVERY_BOUND
"""How long a delivered review job may go without a result while no subagent of the task runs and the session's turn
has ended before the run is started again (module docstring, "A review that runs or ended"): the delivery bound of the
hub's supervision (ADR-1490), as `MERGE_WAIT`. Test (a) of 2026-12-23: a Review 1 subagent whose turn the GitHub quota
ended and a Review 2 whose start failed waited the whole `REVIEW_WAIT` (4 hours) instead."""
AUTO_FIX_WAIT = 2 * DELIVERY_BOUND
"""How long a conflict waits for auto-fix (ADR-1088) without a new head before the session gets the conflict job
(module docstring, point 4). Test (a) of 2026-12-23: the wait `auto_fix` had no bound, and the session merged the base
on an orchestrator's order instead."""
REOFFERS = 2
"""How often the job a session that ended left without its result is offered again to a new session (module docstring,
"An interrupted job"); after that the step's own waits decide, as before."""
REST_KINDS = frozenset({FIX_REVIEW, FIX_CHECKS, CONFLICT, ASK})
"""The jobs ordered again when nobody works on them (`_rested`): those whose result is a new head."""
REST_DOUBLINGS = 3
"""How often the idle bound of such a job doubles (`_idle`): 15, 30, 60 and then every 120 minutes (`FIX_WAIT`)."""
TAKE_WAIT = 4 * DELIVERY_BOUND
"""How long a session may rest beside its undelivered job before the hub replaces it (`untaken.replaced`): one hour, the
time ADR-1517 leaves between two orders of a head, by which the device was told of the job three times. A session the
hub started for the job rests at least as long as `start_wait` says, up to two hours."""
HUB_WAIT = 4 * DELIVERY_BOUND
"""How long the hub has for its own Ready and merge of a finished head that nothing holds (module docstring, "A finished
pull request"): one hour, as `TAKE_WAIT`; the hub decides both every few seconds."""
RERUN_WAIT = timedelta(minutes=15)
"""How long the machine waits for a re-run to show after the job `rerun` (ADR-1467): the same attempts still red after
it give the job `fix_checks`. Facts built that long after a lost job `rerun` was offered again prove as well that its
session started none (`proves`)."""
FACTS_AGE = timedelta(minutes=10)
"""How old usable facts are at most (`automerge.hubfacts.MAX_AGE_S`): after it the hub built them anew."""
LABEL_CI, CLOSING_COMMENT, REVIEW_COMMENT = "label_ci", "closing_comment", "review_comment"
WRITE_KINDS = (LABEL_CI, CLOSING_COMMENT, REVIEW_COMMENT)
"""The GitHub writes the hub makes itself (module docstring, "The hub's own writes"); never code, push or deletion."""
DONE_WRITE, STALE_WRITE = "done", "stale"
"""The outcomes of a hub write that need nothing from the session (module docstring)."""
HELD_STEPS = frozenset({FIXING, CONFLICT, RERUN, ASKED})
"""The steps whose job a write given back never replaces (`_given_back`): their job is what the machine compares."""
NO_OUTCOME = "unclear:no_outcome"
CLAIM_WAIT = timedelta(minutes=10)
"""How long a claimed write may go without its recorded outcome (the call is bounded far below it): after it the
machine ends it `NO_OUTCOME` (`_settled`), so it is never left open."""
Runs = tuple[tuple[int, int], ...]
"""GitHub Actions runs as `(run id, attempt)`."""
Spans = tuple[tuple[datetime, datetime], ...]
"""Times as `(start, end)`, the oldest first."""
ReadFacts = tuple[tuple[str, str | int], ...]
"""A failed read of the hub's reader as `(name, value)` pairs sorted by name, with auto-merge's audit names
(`read_status`, `read_at`, `read_remaining`, `read_reset_at`, `contracts/audit/pr.auto_merge.json`)."""


@dataclass(frozen=True)
class Review:
    """The newest A38 review comment of one run that names the head (`hub.core_review`), or the comment of an older
    head the hub carried over to the head (`carried_from`: that older head; ADR-1468). `comment_id` is None for a row a
    review record wrote (switch `records_decide`): it names no comment."""

    result: str
    comment_id: int | None
    at: datetime
    carried_from: str | None = None
    record_id: str | None = None
    """The review record of the older head a carried review names while `records_decide` is on (`Carry.record_id`)."""


@dataclass(frozen=True)
class Carry:
    """The hub's judgement of one review run for the head (ADR-1468, `agent_hub.coordinator.carry`): whether the comment
    `comment_id` of the older head `head` carries over, and its evidence - the tree SHA or the patch-id that both heads
    share (`carried`); `changed` when the own diff differs, `unproven` when the hub could not prove it the same. While
    `records_decide` is on the older review is a review record (`record_id`, `comment_id` None); the key `record_id`
    is kept only then, so a judgement of a comment keeps its form."""

    run: int
    outcome: str
    head: str
    comment_id: int | None
    at: datetime
    evidence: str | None = None
    value: str | None = None
    record_id: str | None = None

    def json(self) -> dict[str, Any]:
        found: dict[str, Any] = {
            "run": self.run,
            "outcome": self.outcome,
            "head": self.head,
            "comment_id": self.comment_id,
            "at": format_time(self.at),
            "evidence": self.evidence,
            "value": self.value,
        }
        return found if self.record_id is None else {**found, "record_id": self.record_id}

    @staticmethod
    def of(value: Mapping[str, Any]) -> Carry:
        return Carry(
            run=value["run"],
            outcome=value["outcome"],
            head=value["head"],
            comment_id=value["comment_id"],
            at=parse_time(value["at"]),
            evidence=value["evidence"],
            value=value["value"],
            record_id=value.get("record_id"),
        )


SCOPED, FULL = "scoped", "full"
SCOPES = (SCOPED, FULL)
"""The hub's scope of a later Review 1 (`Scope.outcome`, ADR-1476): the interdiff, or the whole diff as before."""


@dataclass(frozen=True)
class Found:
    """An earlier review record with merge blockers that a scope names while `records_decide` is on (ADR-1476,
    `agent_hub.coordinator.scope.record_findings`): the record, its run, its head and the count of its merge blockers -
    the clear facts of `hub.pull_record`; the findings' texts stay sealed."""

    record_id: str
    run: int
    head: str
    blockers: int

    def json(self) -> dict[str, Any]:
        return {"record_id": self.record_id, "run": self.run, "head": self.head, "blockers": self.blockers}

    @staticmethod
    def of(value: Mapping[str, Any]) -> Found:
        return Found(str(value["record_id"]), int(value["run"]), str(value["head"]), int(value["blockers"]))


@dataclass(frozen=True)
class Scope:
    """The hub's scope of Review 1 of a later head (ADR-1476, `agent_hub.coordinator.scope`): `scoped` - the interdiff
    since the last reviewed head `reviewed` (its Review 1 comment `comment_id`), the merge bases of both heads with the
    base branch (`base_from`, `base_to`), the touched files of the pull request, the changed lines of the interdiff in
    them and of the whole own diff, and the earlier review comments with findings (`findings`); `full` - the hub could
    not scope it (`reason`), so Review 1 reviews the whole diff as before. Paths, counts, SHAs and comment IDs only
    (E-67). While `records_decide` is on the reviewed head's Review 1 is a review record (`record_id`, `comment_id`
    None) and the findings are the earlier review records with merge blockers (`records`, `findings` empty): record
    IDs, runs, heads and counts, never a finding's sealed text; the two keys are kept only then, so a scope of comments
    keeps its form."""

    outcome: str
    reviewed: str
    comment_id: int | None
    at: datetime
    base_from: str | None = None
    base_to: str | None = None
    files: tuple[str, ...] = ()
    interdiff_lines: int | None = None
    own_lines: int | None = None
    findings: tuple[int, ...] = ()
    reason: str | None = None
    record_id: str | None = None
    records: tuple[Found, ...] = ()

    def json(self) -> dict[str, Any]:
        found: dict[str, Any] = {
            "outcome": self.outcome,
            "reviewed": self.reviewed,
            "comment_id": self.comment_id,
            "at": format_time(self.at),
            "base_from": self.base_from,
            "base_to": self.base_to,
            "files": list(self.files),
            "interdiff_lines": self.interdiff_lines,
            "own_lines": self.own_lines,
            "findings": list(self.findings),
            "reason": self.reason,
        }
        if self.record_id is None:
            return found
        return {**found, "record_id": self.record_id, "records": [item.json() for item in self.records]}

    @staticmethod
    def of(value: Mapping[str, Any]) -> Scope:
        return Scope(
            outcome=value["outcome"],
            reviewed=value["reviewed"],
            comment_id=value["comment_id"],
            at=parse_time(value["at"]),
            base_from=value["base_from"],
            base_to=value["base_to"],
            files=tuple(value["files"]),
            interdiff_lines=value["interdiff_lines"],
            own_lines=value["own_lines"],
            findings=tuple(value["findings"]),
            reason=value["reason"],
            record_id=value.get("record_id"),
            records=tuple(Found.of(item) for item in value.get("records") or ()),
        )


Reviewed = tuple[str, str, str, str]
"""An earlier head, the ID of its clean review record of one run, the tip of the base the hub's
comparison kept and the proved tip of the base (`Facts.reviewed`, `basehold.held`)."""


@dataclass(frozen=True)
class Facts:
    """What the hub holds of the task's pull request and its main session (`store.facts`)."""

    repo: str
    number: int
    open: bool
    head: str
    draft: bool
    labels: tuple[str, ...]
    private: bool
    mergeable: str
    """GitHub's merge state of the head: `clean` or `conflict` only while the stored answer is current for the head
    (`mergeable_current`, which the hand-offs of a push to the head or to the base clear until the reader's fresh
    answer, and `mergeable_head_sha` the head; `store._PULLS`), else `unknown` (point 4a). GitHub's recorded base of
    the answer (`mergeable_base_sha`, its `baseRefOid`) does not follow the base branch's tip and is not compared."""
    ci: str
    review1: Review | None
    review2: Review | None
    turn_ended: bool
    """The task's newest main session ended its turn (`idle`, `suspended`), or it is gone - ended at least ADR-1517's
    `GUARD_AFTER` ago, or the task has none (`store.gone`) -, so its next job goes to the session the hub starts for it
    (`store.wake`; the addendum of 2026-12-21)."""
    fixer: bool
    carriable: frozenset[int] = frozenset()
    """The runs an older clean review could carry over to the head while the switch is on (ADR-1468)."""
    comparing: frozenset[int] = frozenset()
    """The runs whose clean review of an earlier head the hub still compares with the head (ADR-2930,
    `agent_hub.pulls.review_carry.pending`)."""
    carry_on: bool = False
    """The switch `coordinator_review_carry` is on: only then does a judgement `carried` count (ADR-1468)."""
    rows_open: bool = False
    """The check of the rows of the heavy runs is red, has open runs or is not judged yet, whatever the light checks say
    (`checks.ROWS`, ADR-3478)."""
    checks_stale: bool = False
    """The hub keeps no facts of the head it may decide on now (`store._facts_of`): `ci` is `pending` because nobody
    knows the checks, not because one runs. A push to the base branch alone makes them stale until the next build."""
    light_ran: bool = False
    """The light checks of the trusted lifecycle have a run on the head (`light_missing` false in auto-merge's facts of
    the head)."""
    light_unread: bool = False
    """The facts of the head come from a build that could not read whether its light checks ran
    (`hubfacts.LIGHT_UNREAD`): they look held (`CHECKS_HELD`), but nobody knows them until the next build."""
    scopable: bool = False
    """The switch `coordinator_review1_scope` is on, the hub's reader reads the repository and an earlier head has a
    clean Review 1: the hub can scope Review 1 of the head (ADR-1476)."""
    scope_on: bool = False
    """The switch `coordinator_review1_scope` is on: only then does a scope go into the job (ADR-1476)."""
    overlap: tuple[tuple[str, ...], int] | None = None
    """The files both sides changed since the merge base, kept by the hub's reader for a conflicting head, and the
    count of all (ADR-1469, `basemerge.taken`); None when the hub holds no such list."""
    overlap_pending: bool = False
    """The switch `coordinator_base_merge` is on and the facts of the conflicting head are not built yet (ADR-1469)."""
    rerun: Runs = ()
    """The red runs of the head the hub may re-run once (ADR-1467, `store.triage_of`); empty without the triage."""
    rerun_unread: bool = False
    """`rerun` is empty because a read failed (`store.rerun_unread`): nobody knows which attempts are red. False for a
    red head says that an empty `rerun` is read: none of its runs is re-run any more."""
    hub_reruns: bool = False
    """The hub's writer re-runs the red light checks of the pull request itself (`agent_hub.prflow.live.reruns`; never
    a fork's): the machine orders no job `rerun`, so a head gets one re-run on one path."""
    hub_reran: datetime | None = None
    """When that writer claimed its newest re-run of the head that may have reached GitHub, whatever its switches say
    now (`agent_hub.prflow.live.reran_at`); None without one."""
    stale: int = 0
    """The failures of an older head on this head the hub left out (ADR-1467), for the measurement."""
    light: tuple[str, ...] = ()
    """The light workflows the session starts on push, in parallel with Review 1 (ADR-1478, `store.facts`): empty
    while the switch is off, for a repository without light checks and for a pull request from a fork."""
    branch: str = ""
    """The head branch of the pull request, which a dispatch of the light checks names."""
    base: str = ""
    """The base branch of the pull request, the input `base` of a light workflow that takes it (`light.takes_base`)."""
    hub_writes: bool = False
    """The hub's writer can write for the task's organization now (`writes.writes_for`): the label `ci` and the closing
    comment are the hub's own writes (module docstring, "The hub's own writes")."""
    records: bool = False
    """The switch `records_decide` is on (docs/platform/pull-request-records.md, "When the comments end"): a review job
    asks for the review record of `review.verdict` and for no review comment, and names no label `ci`, which starts
    nothing then (the light checks start on the Review 1 record); off, the jobs are as before."""
    records_decide: bool = False
    """The switches `pull_records`, `pull_records_closing` and `records_decide` are on
    (docs/platform/pull-request-records.md, decision of 2026-12-23): the hub's `closing` record alone counts, so no
    closing comment is posted, by the hub or the session."""
    reviewed: tuple[Reviewed | None, Reviewed | None] = (None, None)
    """The last head with a clean record of Review 1 and of Review 2 while the records decide (`store.reviewed_of`,
    ADR-3099): a review job of a later head names it, so the session gives the reduced review of a conflict resolution
    where the head only merged the base since. None without one, or where no reduced review may be given."""
    reviewed_unread: bool = False
    """An earlier head would be named in `reviewed`, but the hub has no usable facts of the present head yet that say
    whether a person requests changes, or its two heads of the base differ, so only the tip of the base is not proved:
    the job of the run waits at most `CARRY_WAIT` for it (`_awaits_reviewed`)."""
    review2_unread: bool = False
    """The head has no Review 2 of the policy's model, but a valid Review 2 row whose model the reader has not read yet
    (`store.review2_unread`): the machine holds the decision of Review 2 until the reader read it."""
    review2_model: str | None = None
    """The model the `review_2` job names instead of the base's decision: the base's `review2_model` where one of the
    pull request's tasks cannot start the preferred model at all (ADR-1882 second amendment of 2026-12-23,
    `store.unstartable_model`); None: the base's decision (`texts.review2_model`)."""
    wait: tuple[str | None, str | None, ReadFacts] = (None, None, ())
    """Why the checks of the head are not decided yet while `ci` is `pending` (`store.facts`, a `Why`): auto-merge's
    read reason of facts the hub cannot decide on, with its code and failed read, else `fork_head`, `light_missing`,
    `checks_held` or `checks_pending` (`store.wait_of`); none otherwise."""
    unchanged: bool = False
    """The head adds nothing to its base: the reader's count of the files of the pull request's diff against the merge
    base, read for exactly this head, is 0 (`hub.core_pull.changed_files`, ADR-1417 addendum of 2026-12-22). False
    while the count is not read for the head, or names a change."""
    change_read: bool = True
    """The reader's count of changed files names exactly this head (`hub.core_pull.changed_files_head`): only then does
    `unchanged` decide; a newly observed head waits up to `CARRY_WAIT` for it (module docstring, "A head without
    change")."""
    helpers_read: bool = False
    """The hub read the task's subagent sessions (`store.helpers_of`): only then do `helper_busy_since` and
    `helper_quiet_since` decide (module docstring, "A review that runs or ended"); false, the waits are as before."""
    helper_busy_since: datetime | None = None
    """When the newest subagent of the task that still runs (any state but `idle`, `suspended`, `stopped`, `failed`) was
    created; None while none runs. While the hub leads only a review of this pull request counts, or a review whose
    pull request the hub cannot tell (`store.work_on`)."""
    helper_quiet_since: datetime | None = None
    """The newest state change of the task's newest main session or of any of its subagents (their newest
    `hub.session_transition`); None without one. While the hub leads only the changes of the subagents that work on this
    pull request count, and those of the main session while it does (`store.work_on`)."""
    rested_since: datetime | None = None
    """As `helper_quiet_since`, without the changes of subagents the hub ties to no pull request (`store.work_on`), read
    only while the hub leads: the growing time of a delivered job counts from it (`_idle`)."""
    helping: bool = False
    """A subagent that works on this pull request runs, a review or not (`store.work_on`), read only while the hub
    leads."""
    writing: bool = False
    """A subagent that wrote this pull request runs and does not only wait for a test run or the checks of the pushed
    head (`store.work_on`), read only while the hub leads: the first Review 1 of the head waits for it (`_authored`)."""
    mixed: bool = False
    """The main session's turn runs on several jobs given together, one of them of this pull request, or began with a
    job of it that another one replaced since (`store.Working.mixed`), read only while the hub leads: a job that writes
    the head waits for its end (`_parked`)."""
    rested: datetime | None = None
    """Since when the task's newest main session rests, None while its turn runs or may go on (`State.taken`); the time
    of the pass for one whose turn hangs (`store.hung`)."""
    testing: bool = False
    """The main session waits for a test run or the checks it started after the newest push to this pull request
    (`store.work_on`), read only while the hub leads: it finished the head."""
    reviewing_since: datetime | None = None
    """As `helper_busy_since`, but only of a review the hub ties to this pull request (`store.work_on`), read only while
    the hub leads: only such a review holds the first job of a run (`_review_running`)."""
    review_waits: bool = False
    """The newest review subagent of this pull request that counts as running waits for a device (`store.work_on`), read
    only while the hub leads: `REVIEW_WAIT` has not begun, and no second one is ordered beside it."""
    review_began: datetime | None = None
    """When that subagent began to work, else when it was created; None without one (`store.work_on`)."""
    review_created: datetime | None = None
    """When that subagent was created; None without one (`store.work_on`). `helper_busy_since` and `reviewing_since` may
    name another review: a lane, or a Review 1 left over after its result (`_newest_of_run`)."""
    review_refused: datetime | None = None
    """When the newest request for a subagent of this pull request was refused for a limit, with no review subagent
    created since (`store.work_on`), read only while the hub leads: such a run is no try (`_review`)."""
    own_review_since: datetime | None = None
    """When the newest running review was created that the session started without a job of the hub, after the newest
    push to this pull request, and that may be of its head (`store.Working.own_review`), read only while the hub leads:
    it holds the first job of a run (`_review_running`) and takes the place of one no session got yet (`_beside`)."""
    wrote_at: datetime | None = None
    """The newest operation of the main session on this pull request that writes a head (`store.AUTHOR_WRITES`), by its
    end, or its start while it runs, or the end of a subagent that wrote no pull request, read only while the hub leads:
    the session may still build the head."""
    building: bool = False
    """A subagent that is no review runs and wrote no pull request yet (`store.Work.building`), read only while the hub
    leads: the session's own turn waits for it, so the head may still be built (`_own_turn_until`)."""
    gone: bool = False
    """The task's newest main session ended at least ADR-1517's `GUARD_AFTER` ago, or the task has none
    (`store.gone`): a job delivered to a session that ended is offered again (module docstring, "An interrupted
    job")."""
    lost: bool = False
    """The delivered job of this pull request went to a main session another one took the place of since, that one had
    `REVIEW_IDLE` of its first turn to go on with it, and nothing that can answer it runs (`store._lost`), read only
    while the hub leads: the job is offered again, whatever else the task works on (`_interrupted`)."""
    lost_at: datetime | None = None
    """From when that job counts as `lost` while nothing changes (`store.Work.lost_at`), read as it: until then the
    session of today may go on with it, so nothing else orders it again (`_left`). None for a job no other session took
    over, while that one has not begun (`starting`), and while something that may answer it runs."""
    starting: bool = False
    """Another main session took the place of the one that got that job and has not begun its first turn
    (`store.Work.starting`), read as `lost`: it may take the job over, so the job is left to it (`_left`)."""
    proven_at: datetime | None = None
    """Until when the usable facts of the head prove its checks (`hub.core_pull_facts.proven_at`): what GitHub did since
    may be missing in them (`proves`). None for unusable facts, and for those of a hub that kept no such time."""
    built_at: datetime | None = None
    """When the hub built those facts, or until when it proved them anew (`hub.core_pull_facts.built_at`); None for
    unusable ones. Unlike `proven_at` it moves on also while GitHub sends nothing: usable facts are never older than
    `FACTS_AGE`."""
    operating: bool = False
    """An operation of the task is `accepted` or `executing` (`store.operating`): the session works on its job - a
    `test.run` of the review, for example - although no session runs, so a review run is not judged
    ended (`_run_ended`). While the hub leads only an operation on this pull request counts (`store.work_on`)."""
    checking: bool = False
    """A check run of the head has not ended (`store.checking`), whoever started it: a light check, or a run the
    session waits for, whose result it pushes (`_unpushed`)."""
    checked_at: datetime | None = None
    """When the newest check run of the head ended (`store.checking`); None without one."""
    leads: bool = False
    """The hub leads the task's workgroup (`hubleads`; module docstring, "The hub leads"); false, as before."""
    operated_at: datetime | None = None
    """When the newest operation of the task on this pull request ended (`store.work_on`; only one that ended within
    `DELIVERY_BOUND`), read only while the hub leads."""
    may_work: bool = False
    """The turn that got the delivered job of this pull request runs, or a subagent started for that job works, or did
    within `DELIVERY_BOUND`, though none wrote its head yet (`store._may_work`), read only while the hub leads. Only
    `_idle` reads it: no review and no first job waits for it."""
    untied: bool = False
    """What `operating`, `helping` and `helper_busy_since` name is only work the hub can tie to no pull request
    (`store.work_on`), read only while the hub leads: it does not hold the repeat of a delivered job (`_idle`)."""
    held: bool = False
    """The pull request waits for a person (`agent_hub.personwaits`, ADR-1517), read only while the hub leads: its Ready
    and its merge wait, nothing before them (ADR-3398)."""
    timed_out: tuple[int, ...] = ()
    """The red check runs of the head that only their time limit or a proven failure of a runner or of GitHub ended,
    when no other check of it is red (`store.timed_out_of`); empty while the hub does not lead."""
    first_loss: bool = False
    """Each workflow such an end stopped has no other run of the head (`automerge.check_details.FIRST_LOSS`), so the hub
    still starts it once more (`_second_start`); false while the hub does not lead."""
    restart_until: datetime | None = None
    """Until when the planner waits for the newest second start the hub carried out of such runs in the present open
    cycle (`agent_hub.prflow.plan.restart_end`, `_second_end`); None without one, and read only with `timed_out`."""
    fix_open: bool = False
    """Auto-fix (ADR-1088) ordered the conflict of the head and that order still stands (`autofix.store.repairing`),
    read only while the hub leads: the machine orders no second one."""
    merge_last: str | None = None
    """GitHub's last answer for exactly this head, `clean` or `conflict`, current or not (`hub.core_pull.mergeable` with
    `mergeable_head_sha` the head); None when it gave none yet. It decides while `mergeable` is `unknown` (point 4a)."""
    unreadable: bool = False
    """The hub's reader cannot read the repository now (throttled, not configured or a failed read): a fresh answer of
    GitHub may not come for long, so the machine does not wait for one (point 4a)."""
    light_absent: bool = False
    """The hub knows that the light checks of the head have no run (`store.light_absent`) or, where the platform runs
    them itself (`light.PLATFORM`), that they have not begun since the clean Review 1 or stopped (`light_begun`); False
    while it does not know. Read only while the hub leads."""
    light_lost: bool = False
    """The planner asked `ci_lost` for the head in its present open cycle (`agent_hub.prflow.live.starts_of`): its start
    of the light checks and the recovery brought no run, and it plans no further one. Read only while the hub leads and
    the light checks are missing (`light_absent`)."""
    light_tried: datetime | None = None
    """When the hub claimed its newest start or recovery of those light checks; None without one. Read as
    `light_lost`."""
    hold_read: bool = False
    """The hub read what holds the head from its Ready or its merge (`finish.hold_of`); only while the hub leads and the
    checks of the head are green."""
    hold: str | None = None
    """What holds it: one of `JOB_HOLDS` or `PERSON_HOLDS` or `EARLIER_OPEN` or `NO_CHANGE_YET` or `QUIET_TIME`;
    None when nothing does but the hub's own next step."""
    session_ready: bool = False
    """That hold keeps a draft from the hub's own Ready, but not from the one its session requests
    (`finish.hold_of`); of requested changes once a session got the job of each (`_finished`)."""
    merging: bool = False
    """A merge request of exactly this head waits or runs (`finish.merging_of`), read only while nothing holds it."""
    merge_ended: datetime | None = None
    """When the newest merge request of the pull request ended, where it was of this head; read as `merging`."""
    merge_code: str | None = None
    """The reason the merge executor gave that request (`hub.merge_request.reason`)."""
    requests: tuple[int, ...] | None = None
    """The requests for changes that stand, by GitHub's ID of the review (`finish.requests_of`); `UNNAMED` for one of a
    build that names none, None while the hub does not know."""
    refused: tuple[tuple[str, str], ...] = ()
    """The rows of the list of test runs the pull request may not ignore, each with its reason
    (`agent_hub.automerge.ignores.refused`, ADR-3374): no check on GitHub is red for them."""
    notice: bool = False
    """The hub judged the database change notice of the head and it did not pass (`check_details.held` with
    `database_notice.MISSING`, ADR-3826): no check on GitHub is red for it, the text of the pull request lacks the
    line."""
    unfit: bool | None = None
    """The migrations of the head do not fit the tip of its base (`finish.unfit`); None while the hub has no usable
    facts that say it. Read only while the hub leads."""
    base_checks: tuple[tuple[str, str], ...] = ()
    """The red checks of the head, each with its state at the tip of the base (`basered.read`); empty while the checks
    of the head are not red or the hub does not lead."""

    @property
    def labelled(self) -> bool:
        """The pull request carries the label `ci` (any case, surrounding whitespace ignored, as ADR-983 compares)."""
        return any(label.strip().lower() == "ci" for label in self.labels)


@dataclass(frozen=True)
class Order:
    """One job for the session: its kind, the head it is for and the facts its text names (`texts.text`)."""

    id: UUID
    kind: str
    head: str
    at: datetime
    run: int | None = None
    comment_id: int | None = None
    reason: str | None = None
    comments: tuple[int | None, ...] = ()
    """The review comments the job names (Review 2: Review 1's; closing: both), None for a review row of a review
    record, which names no comment (`Review.comment_id`)."""
    labels: tuple[str, ...] | None = None
    report: bool = False
    delivered_at: datetime | None = None
    session_id: UUID | None = None
    carried: tuple[str | None, str | None] = (None, None)
    """The older head each review of `comments` was carried over from (Review 1, Review 2), None for a review of the
    head itself (ADR-1468)."""
    carried_records: tuple[str | None, str | None] = (None, None)
    """The review record of the older head each review of `carried` names while `records_decide` is on, None for a
    comment; kept only when one is named, so a job of comments keeps its form."""
    scope: Scope | None = None
    """The hub's scope of the job `review_1` of a later head (ADR-1476), None for a review of the whole diff."""
    paths: tuple[str, ...] | None = None
    overlap: int | None = None
    runs: Runs = ()
    light: tuple[str, ...] = ()
    branch: str | None = None
    base: str | None = None
    hub: bool = False
    """The hub makes the GitHub write of this job itself (module docstring, "The hub's own writes"): the label `ci` of a
    `review_2` job, the closing comment of a `closing` job."""
    records: bool = False
    """The job names the review record of `review.verdict` instead of a review comment (`Facts.records`): a review job
    asks for the record, a fix job and a `rerun` that leaves a review running name the record's findings."""
    findings: bool = False
    """A `fix_checks` job while the record decides also names the findings of the head's Review 1 record (ADR-1478):
    its review row names no comment, so `comment_id` cannot tell it."""
    recorded: bool = False
    """A `closing` job whose closing the hub's `closing` record alone keeps (`Facts.records_decide`): nobody posts the
    closing comment."""
    outcome: str | None = None
    """The outcome of the hub's write a `write_back` job gives back (its kind is `reason`)."""
    write: Write | None = None
    """The review comment a `write_back` job gives back (its facts, from which the job text rebuilds the record)."""
    overdue: bool = False
    """The job stayed unconfirmed for `DELIVERY_BOUND` (module docstring, "An unconfirmed job"): set once, audited once
    `undelivered` by the hub (`store.step`), which tells the device again."""
    woken: UUID | None = None
    """The newest main session the hub started for this job because the task's newest main session had ended or did not
    take the job (`store.wake`)."""
    told: int = 0
    """How often the device was told of the undelivered job again after it became `overdue` (`retold`); kept only when
    it was, as `starts`."""
    starts: int = 0
    """How many main sessions the hub started for this job before `woken`; each more waits longer (`start_wait`)."""
    able_since: datetime | None = None
    """Since when the resting session could have taken the undelivered job without a break, in the last minutes before
    it is replaced (`untaken.able`, ADR-3370); a short outage of its device and a resume keep it. Kept only while it is
    known."""
    able_seen: datetime | None = None
    """The newest contact of the session's device a pass saw since `able_since`, in rest and during a resume, up to
    `untaken.SEEN_STEP` behind while the device stays online; kept only with it."""
    involved: tuple[tuple[str, str], ...] = ()
    """The task's involvement rows of the pull request a `hand_back` job names, as `(row ID, role)`: the row ID of a
    device's row is the ID of its operation, by which the session finds the pull request the hub cannot name."""
    review2: str | None = None
    """The model a `review_2` job names instead of the base's decision (`Facts.review2_model`, ADR-1882 second
    amendment of 2026-12-23); None: the base's decision."""
    reoffered: int = 0
    """How often this job was offered again after the session it was delivered to ended without its result (module
    docstring, "An interrupted job"), at most `REOFFERS`."""
    rested: int = 0
    """How often this job was ordered again because nobody worked on it (module docstring, "A job nobody works on"),
    without a limit; it counts no offer of `reoffered`."""
    leads: bool = False
    """The hub leads the pull request (`Facts.leads`): the job's text says what never holds a step (`texts.LEADS`)."""
    reviewed: Reviewed | None = None
    """The last head with a clean record of a review job's run, with that record (`Facts.reviewed`); kept only when
    named, so every other job keeps its form."""
    parked: bool = False
    """No session gets the job while its turn runs: that turn is on this pull request, and the job writes the head
    (`_parked`); kept only while it holds."""
    waited: bool = False
    """The job was `parked` once: a session at rest got it, however its turn before ended (`store.delivered`)."""
    offered: datetime | None = None
    """When a job that was `parked` could first be handed over; kept only then. Its delivery counts from here."""
    held: str | None = None
    """What keeps the session that does not take the job from being replaced (`TAKE_HOLDS`, `untaken`); kept only while
    something does."""
    mid: bool = False
    """The job reached a session whose turn on other work ran already (`store.delivered`): the session hands it over and
    goes on with that work, so the job does not turn it to this pull request (`store.Touch.mid`)."""
    requests: tuple[int, ...] = ()
    """The requests for changes the job `changes_requested` came for (`Facts.requests`) as far as they stand; stored
    also when none does any more, since a job without the field is one of before the IDs (`State.of`)."""
    refused: tuple[tuple[str, str], ...] = ()
    """The refused rows a `fix_checks` job names (`Facts.refused`); kept only when there are any."""
    notice: bool = False
    """A `fix_checks` job names the database change notice the hub judged and that did not pass (`Facts.notice`); kept
    only when it does."""
    code: str | None = None
    """The reason of the newest merge request of the head (`Facts.merge_code`), of a job `ask` for `MERGE_STOPPED` or
    `NOT_MERGED`; kept only when it has one."""
    merging: bool = False
    """That request had not ended when the job was given (`Facts.merging`); kept only then."""
    hub_since: datetime | None = None
    """The `State.hub_since` that ended in this job `NOT_MERGED`, later by the time the facts were stale since
    (`_fresh`): a merge request that starts before a session got the job goes on from it (`_merges_again`); kept only
    with that reason."""
    unproven: bool = False
    """A job `rerun` no session got is on offer although the facts do not prove a run of it red, since its wait for that
    proof is over (`_rerun_hidden`); kept only until a pass has it (`_proven`)."""

    def json(self) -> dict[str, Any]:
        return {
            **({"unproven": True} if self.unproven else {}),
            **({"hub_since": format_time(self.hub_since)} if self.hub_since is not None else {}),
            **({"refused": [list(item) for item in self.refused]} if self.refused else {}),
            **({"notice": True} if self.notice else {}),
            **({"code": self.code} if self.code is not None else {}),
            **({"merging": True} if self.merging else {}),
            **({"requests": list(self.requests)} if self.requests or self.reason == CHANGES_REQUESTED else {}),
            **({"parked": True} if self.parked else {}),
            **({"waited": True} if self.waited else {}),
            **({"offered": format_time(self.offered)} if self.offered is not None else {}),
            **({"held": self.held} if self.held is not None else {}),
            **({"mid": True} if self.mid else {}),
            **_overlap_json(self),
            **({"reviewed": list(self.reviewed)} if self.reviewed is not None else {}),
            **({"leads": True} if self.leads else {}),
            **({"review2": self.review2} if self.review2 is not None else {}),
            **({"reoffered": self.reoffered} if self.reoffered else {}),
            **({"told": self.told} if self.told else {}),
            **({"starts": self.starts} if self.starts else {}),
            **({"able_since": format_time(self.able_since)} if self.able_since is not None else {}),
            **({"able_seen": format_time(self.able_seen)} if self.able_seen is not None else {}),
            **({"rested": self.rested} if self.rested else {}),
            **_records_json(self.carried_records),
            **({"hub": True} if self.hub else {}),
            **({"records": True} if self.records else {}),
            **({"findings": True} if self.findings else {}),
            **({"recorded": True} if self.recorded else {}),
            **({"involved": [list(item) for item in self.involved]} if self.involved else {}),
            **({"outcome": self.outcome} if self.outcome is not None else {}),
            **({"write": self.write.json()} if self.write is not None else {}),
            "overdue": self.overdue,
            "woken": None if self.woken is None else str(self.woken),
            "id": str(self.id),
            "kind": self.kind,
            "head": self.head,
            "at": format_time(self.at),
            "run": self.run,
            "comment_id": self.comment_id,
            "reason": self.reason,
            "comments": list(self.comments),
            "labels": None if self.labels is None else list(self.labels),
            "report": self.report,
            "delivered_at": None if self.delivered_at is None else format_time(self.delivered_at),
            "session_id": None if self.session_id is None else str(self.session_id),
            "carried": list(self.carried),
            "scope": None if self.scope is None else self.scope.json(),
            "runs": [list(item) for item in self.runs],
            "light": list(self.light),
            "branch": self.branch,
            "base": self.base,
        }

    @staticmethod
    def of(value: Mapping[str, Any]) -> Order:
        labels, delivered, session = value["labels"], value["delivered_at"], value["session_id"]
        carried = value.get("carried") or (None, None)  # a job of a state written before ADR-1468 names none
        scope = value.get("scope")  # none in a job written before ADR-1476
        woken = value.get("woken")  # neither in a job written before the delivery wait (2026-12-21)
        reviewed = [str(item) for item in value.get("reviewed") or ()]  # nor before ADR-3099
        return Order(
            # none without its base commit and the proved tip of the base: such a job is the full review
            reviewed=(reviewed[0], reviewed[1], reviewed[2], reviewed[3]) if len(reviewed) == 4 else None,
            overdue=value.get("overdue") is True,
            woken=None if woken is None else UUID(woken),
            runs=runs_of(value.get("runs")),  # a job stored before ADR-1467 has none
            light=tuple(value.get("light") or ()),  # nor before ADR-1478
            branch=value.get("branch"),
            base=value.get("base"),
            hub=value.get("hub") is True,  # nor before the hub's own writes
            records=value.get("records") is True,  # nor before the end of the comments
            findings=value.get("findings") is True,
            recorded=value.get("recorded") is True,  # nor before the closing record (2026-12-23)
            outcome=value.get("outcome"),
            write=None if value.get("write") is None else Write.of(value["write"]),
            involved=tuple((str(item[0]), str(item[1])) for item in value.get("involved") or ()),  # `hand_back` only
            review2=value.get("review2"),  # none in a job written before ADR-1882's second amendment of 2026-12-23
            reoffered=int(value.get("reoffered") or 0),  # none in a job written before an interrupted job came again
            told=int(value.get("told") or 0),  # neither in a job written before ADR-3370
            starts=int(value.get("starts") or 0),
            able_since=None if value.get("able_since") is None else parse_time(value["able_since"]),
            able_seen=None if value.get("able_seen") is None else parse_time(value["able_seen"]),
            rested=int(value.get("rested") or 0),  # nor before ADR-3364
            leads=value.get("leads") is True,  # none in a job written before the hub leads
            carried_records=_records_of(value),
            id=UUID(value["id"]),
            kind=value["kind"],
            head=value["head"],
            at=parse_time(value["at"]),
            run=value["run"],
            comment_id=value["comment_id"],
            reason=value["reason"],
            comments=tuple(value["comments"]),
            labels=None if labels is None else tuple(labels),
            report=value["report"],
            delivered_at=None if delivered is None else parse_time(delivered),
            session_id=None if session is None else UUID(session),
            carried=(carried[0], carried[1]),
            scope=None if scope is None else Scope.of(scope),
            parked=value.get("parked") is True,  # none of these in a job written before ADR-3486
            waited=value.get("waited") is True,
            offered=None if value.get("offered") is None else parse_time(value["offered"]),  # nor before ADR-4700
            held=value.get("held"),
            mid=value.get("mid") is True,
            unproven=value.get("unproven") is True,
            requests=tuple(int(item) for item in value.get("requests") or ()),
            refused=tuple((str(item[0]), str(item[1])) for item in value.get("refused") or ()),
            notice=value.get("notice") is True,  # none in a job written before ADR-3826's amendment of 2026-12-28
            code=value.get("code"),
            merging=value.get("merging") is True,
            hub_since=_hub_since_of(value),
            **_overlap_of(value),
        )


def _hub_since_of(value: Mapping[str, Any]) -> datetime | None:
    """`Order.hub_since` of a job's JSON. A job `NOT_MERGED` written before it was kept (#4844) counts from `HUB_WAIT`
    before the job: the hub's hour was over by then, so it began no later. A merge takes such a job back like any other
    (`_merges_again`), at most `CHECKS_WAIT` less that hour after it was ordered."""
    if value.get("hub_since") is not None:
        return parse_time(value["hub_since"])
    return parse_time(value["at"]) - HUB_WAIT if value["reason"] == NOT_MERGED else None


def _records_json(found: tuple[str | None, str | None]) -> dict[str, Any]:
    """The carried review records of a job or a write in its JSON (`Order.carried_records`); nothing when none is
    named, so a job or a write of comments is written as before."""
    return {} if found == (None, None) else {"carried_records": list(found)}


def _records_of(value: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The carried review records of a job or a write from its JSON (`_records_json`); none when it names none."""
    found = value.get("carried_records") or (None, None)
    return (found[0], found[1])


def _overlap_json(order: Order) -> dict[str, Any]:
    """The list of a conflict job (ADR-1469) in its JSON; nothing for a job without one, so a state of ADR-1417 is
    written as before."""
    if order.paths is None:
        return {}
    return {"paths": list(order.paths), "overlap": order.overlap}


def _overlap_of(value: Mapping[str, Any]) -> dict[str, Any]:
    """The list of a conflict job from its JSON (`_overlap_json`); a stored job without one has none."""
    if value.get("paths") is None:
        return {}
    return {"paths": tuple(value["paths"]), "overlap": value["overlap"]}


@dataclass(frozen=True)
class Write:
    """One GitHub write the hub makes itself for the head (module docstring, "The hub's own writes"): its kind, the
    head, when it was recorded, the facts its text is built from - the review comments and the heads they were carried
    from (`closing_comment`), the run, the reviewer's session, its passes, its model fields and the auto-merge class it
    confirmed (`review_comment`) - and, once the writes job took it, when it claimed it and how it ended (`done`,
    `refused:<code>`, `failed`, `stale`). IDs, counts, SHAs, codes and the model fields only (E-67): every text is
    written from these facts at the write and kept only on GitHub."""

    id: UUID
    kind: str
    head: str
    at: datetime
    comments: tuple[int | None, ...] = ()
    """As `Order.comments`: None for a review row of a review record."""
    carried: tuple[str | None, str | None] = (None, None)
    carried_records: tuple[str | None, str | None] = (None, None)
    """As `Order.carried_records`."""
    run: int | None = None
    session_id: UUID | None = None
    passes: int | None = None
    model: tuple[str, str, str] | None = None
    """Provider, model label and model number of the reviewer's session (KONZEPT E-80), `review_comment` only."""
    confirmed: str | None = None
    claimed_at: datetime | None = None
    outcome: str | None = None
    back: bool = False
    """The machine gave the write back to the session (`_given_back`): once."""

    @property
    def open(self) -> bool:
        """Not claimed yet: the writes job may still take it."""
        return self.claimed_at is None and self.outcome is None

    @property
    def failed(self) -> bool:
        """It ended without being written and not because it no longer applied (module docstring)."""
        return self.outcome is not None and self.outcome not in (DONE_WRITE, STALE_WRITE)

    def json(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "kind": self.kind,
            "head": self.head,
            "at": format_time(self.at),
            "comments": list(self.comments),
            "carried": list(self.carried),
            "run": self.run,
            "session_id": None if self.session_id is None else str(self.session_id),
            "passes": self.passes,
            "model": None if self.model is None else list(self.model),
            "confirmed": self.confirmed,
            "claimed_at": None if self.claimed_at is None else format_time(self.claimed_at),
            "outcome": self.outcome,
            **({"back": True} if self.back else {}),
            **_records_json(self.carried_records),
        }

    @staticmethod
    def of(value: Mapping[str, Any]) -> Write:
        carried, model, session = value.get("carried") or (None, None), value.get("model"), value.get("session_id")
        claimed = value.get("claimed_at")
        return Write(
            id=UUID(value["id"]),
            kind=value["kind"],
            head=value["head"],
            at=parse_time(value["at"]),
            comments=tuple(value.get("comments") or ()),
            carried=(carried[0], carried[1]),
            carried_records=_records_of(value),
            run=value.get("run"),
            session_id=None if session is None else UUID(session),
            passes=value.get("passes"),
            model=None if model is None else (str(model[0]), str(model[1]), str(model[2])),
            confirmed=value.get("confirmed"),
            claimed_at=None if claimed is None else parse_time(claimed),
            outcome=value.get("outcome"),
            back=value.get("back") is True,
        )


@dataclass(frozen=True)
class State:
    """The driver state kept in `hub.task_mode.driver_state` (`json`, `of`); `{}` and null are the start."""

    step: str = START
    repo: str | None = None
    number: int | None = None
    head: str | None = None
    rounds: int = 0
    tries: int = 0
    since: datetime | None = None
    closed_head: bool = False
    order: Order | None = field(default=None)
    carry: tuple[Carry, ...] = ()
    """The hub's judgements of the head's review runs, at most one per run and source (ADR-1468, `judged`)."""
    own_review1: bool = False
    """The head needs its own Review 1: its light checks did not start on the carried one (module docstring)."""
    scope: Scope | None = None
    """The hub's scope of Review 1 of the head, None while it has none (ADR-1476)."""
    reran: Runs = ()
    """The runs of the head the job `rerun` named (ADR-1467): a head gets that job once. With `rerun_since` those the
    hub re-runs itself, without a job."""
    rerun_since: datetime | None = None
    """When the machine first left the red runs of the head to the hub's own re-run (`_hub_retries`); None for the job
    `rerun`."""
    stale: int = 0
    """The most failures of an older head the hub left out on this head (ADR-1467, `Facts.stale`)."""
    lit: bool = False
    """A `review_1` job of the head named its light checks (ADR-1478): every later job of the head names none."""
    running: int | None = None
    """The review run whose subagent a `rerun` or `fix_checks` job of a red light check left running (ADR-1478): the
    machine goes back to waiting for its result instead of ordering the run once more. A `fix_checks` job with run 1
    ends Review 1 (`texts.STOP_REVIEW`)."""
    running_since: datetime | None = None
    """When the wait for that review began (`_began` of its step): the wait and the freshness of an invalid record count
    from there again, as if the review step had never been left."""
    start_reason: str | None = None
    """Why the machine stays in `start` while the hub keeps no pull request of the task: auto-merge's reason of a link
    without facts (`agent_hub.automerge.reads.READ_REASONS`, `store.start_reason_of`); in `handed_back` the reason the
    hand-back names (`store.hand_backs`); None in every other step."""
    start_code: str | None = None
    """The code of `start_reason` `read_failed` or `read_throttled` (for example `not_configured`, `rate_limited`), as
    auto-merge names it; else None."""
    start_read: ReadFacts = ()
    """The failed read behind `start_reason` `read_failed` or `read_throttled`, as auto-merge's audit names it
    (`read_status`, `read_at`, `read_remaining`, `read_reset_at`; only those the hub holds); none otherwise. A change of
    these alone is kept, never audited again (`store.step`)."""
    writes: tuple[Write, ...] = ()
    """The hub's own GitHub writes of the head (module docstring, "The hub's own writes"), open or ended."""
    wait_reason: str | None = None
    """Why the machine waits in a step without a job (module docstring, "Silent waits"): one of `WAITS` or auto-merge's
    read reason of facts it cannot decide on; None while it gives or waits for a job, and in `start`
    (`start_reason`)."""
    wait_code: str | None = None
    """The code of `wait_reason` `read_failed` or `read_throttled`, as `start_code`; else None."""
    wait_read: ReadFacts = ()
    """The failed read behind `wait_reason` `read_failed` or `read_throttled`, as `start_read`."""
    merge_since: datetime | None = None
    """When the wait `merge_unknown` of the head began (point 4a, bounded by `MERGE_WAIT`); None outside it. A new job,
    step or head clears it."""
    limited: tuple[int, ...] = ()
    """The runs of the head that something outside the change ended (`Facts.timed_out`) whose second start the machine
    waits for, or waited for: a later red head of some of them is the same wait, and one of other runs is a red head,
    unless those had no second start yet (`_second_start`)."""
    limited_since: datetime | None = None
    """When that wait began; it lasts longer where the hub's newest start came late (`_second_end`)."""
    silent_since: datetime | None = None
    """Since when the machine waits without a job and without a named reason, while the hub leads (`_named`)."""
    conflict_given: bool = False
    """The conflict of the head was ordered while the hub leads, by the machine or by an order of auto-fix the machine
    waited for: nobody orders a second job of it (`conflict_ordered`); only the job itself may come again (`_rested`,
    `_interrupted`). A new head or a clean merge state clears it."""
    hidden_since: datetime | None = None
    """Since when the facts hide the head's job without a break (`hidden`): stale ones that for the rows of the heavy
    runs, with their read reason as `wait_reason`, and facts that do not tell the red attempts a job `rerun`, as
    `rerun_pending`; None while the job is listed or there is none."""
    rows_got: bool = False
    """A session got the job for the rows of the heavy runs of this head, whose round is counted (`_had_rows`): when it
    comes again after another job or a wait for the checks, it counts none. A new head clears it."""
    late_since: datetime | None = None
    """Since when the head waits for its review job only for the hub's own knowledge (`LATE_WAITS`), whichever of these
    waits it is; None outside them. Kept only while the hub leads (`_lateness`)."""
    late: str | None = None
    """The start is late (module docstring, "A late start is an error"): its cause, one of `LATE_CAUSES`; None while it
    is not."""
    hub_since: datetime | None = None
    """Since when the finished head waits for the hub's own Ready or merge with nothing that holds it (`_finished`),
    later by the time its facts were stale; a new step clears it."""
    stale_since: datetime | None = None
    """Since when the facts of the finished head are stale without a break, while the hub leads and the step is `done`
    or `asked` with the job `NOT_MERGED` (`_fresh`)."""
    stale_spans: Spans = ()
    """The times the facts of the finished head were stale, each up to the first fresh pass after it, the oldest first:
    an end of a check run or merge request counts later by what of them is after it (`_lost`). Those no known end lies
    between are one (`_spans`). Kept only with `hub_since`, the state's own or the one of the job `NOT_MERGED`."""
    ready_open: bool = False
    """The hub closed the head without the job `closing` (`_checks`), so nobody asked the session for its Ready: that
    job still comes, once, when the hub's own Ready turns out to be held (`_ready_left`)."""
    unread_since: datetime | None = None
    """Since when the hub's reader has not read the model of the head's Review 2 (`Facts.review2_unread`), in whatever
    step the head is (`_unread_long`); kept only while the hub leads."""
    changes: tuple[int, ...] = ()
    """The requests for changes whose job a session got (`Facts.requests`); each stays over a new head until it is
    gone."""
    taken: tuple[UUID, datetime] | None = None
    """The session whose turn the newest delivered job of the pull request began (not one handed into a turn,
    `Order.mid`), and when: kept until a pass sees that session at rest after it, also when a further job or a new head
    took the job's place in that turn (`store.Working.mixed`)."""
    fork_wait: bool = False
    """`checks` waits for light checks the hub never starts (module docstring, "A branch in a fork"), whatever
    `wait_reason` a later pass named; a run of them clears it, also when a pass sees it only by the job for the rows of
    the heavy runs, which comes after fully green light checks (`_order`), and so does a new head."""
    held_run: int | None = None
    """The review run whose first job waits for a review that runs already (`_first_review`), beside the reason
    `review_running`: the step may still be the one of Review 1, whose delivered job has the same reason (`_BY_STEP`).
    Any other reason clears it (`_waiting`)."""
    wait_until: datetime | None = None
    """Until when the wait lasts at the latest while the facts stay as they are, for a wait whose end the rest of the
    state does not tell. It decides nothing: `nextstep` shows it (ADR-3368). Every decision starts without it,
    so an end never outlives the wait it was named for (`decide`)."""
    checks_since: datetime | None = None
    """Since when the head waits for its checks while the hub leads, whatever steps came between: `CHECKS_WAIT` counts
    once per head from here (`_checks_end`). The end of its light checks (`_unstuck`) and the job `ask` of that wait
    clear it, and so does a new head; a fork's run starts it anew (`_checking`), and a wait for a red base in between
    moves it (`_base_over`). A lost job `rerun` that waits for them begins it with its delivery
    where it is unset (`_rerun_held`)."""
    stuck_since: datetime | None = None
    """Since when nothing makes those checks green by itself: they are held (`CHECKS_HELD`), or no run of the light
    checks exists (`_stuck`). It bounds the wait by `LIGHT_WAIT` and stays with the job `ask` it led to, whose cause is
    over once a check runs (`_cause_over`)."""
    endless: bool = False
    """No time ends the wait, although the step's job alone would tell one: `nextstep` shows no end. As `wait_until` it
    decides nothing, and every decision starts without it."""
    queue_place: int | None = None
    """The place of the head in the queue for the heavy runs of its task, 1 for the next one, kept from the pass that
    last put it there until a job or another step (`agent_hub.coordinator.heavyqueue`)."""
    queued_since: datetime | None = None
    """Since when the head waits for its turn, also over stale facts in between; a job or a new head clears it."""
    heavy_rested: int = 0
    """How often nobody worked on the job for the rows of this head before it went back into the queue
    (`Order.rested`): so often it stands behind the others, and its next job goes on with the growing bound."""
    base_since: datetime | None = None
    """Since when the head waits for its red base (`_on_red_base`); None while it does not."""
    base_used: int = 0
    """The seconds the head's earlier waits for its red base took (`_base_over`), at most `CHECKS_WAIT`."""
    base_names: tuple[str, ...] = ()
    """The red checks of the head that were red at the tip of its base when the hub last knew their result there
    (`_base_known`): a new tip that has no result of them yet ends neither that wait nor Review 1."""
    total: int = 0
    """The rounds of the pull request over all its heads, also over the job `ask`, after which `rounds` starts from zero
    (module docstring, "Rounds that do not end"). A state stored before it has those of `rounds`."""
    spent: int = 0
    """The rounds this head counted by its own jobs (`_round`)."""
    defective: bool = False
    """A review of this head found defects while the hub leads, and no newer one is clean: the head after it counts a
    round in `total` (`_observed`)."""
    repeats: str | None = None
    """What repeats without an end now, one of `REPEATS`; only while the hub leads (`_repeating`)."""
    arrived: datetime | None = None
    """When the machine first saw this head: the pause after many rounds counts from here (`_paused`), whatever step or
    withdrawn job set `since` anew. None in a state stored before it, whose pause counts from `since`."""

    @property
    def repeated(self) -> int:
        """How often what `repeats` names came: the rounds of the pull request, or how often its job came again."""
        if self.repeats == JOB_AGAIN and self.order is not None:
            return self.order.rested
        return self.total

    @property
    def waiting(self) -> bool:
        """The state holds a job not delivered yet."""
        return self.order is not None and self.order.delivered_at is None

    def judged(self, run: int, records: bool | None = None) -> Carry | None:
        """The hub's judgement of review run `run` for the head, None while it has none. With `records` (the switch
        `records_decide`, docs/platform/pull-request-records.md, "With the record deciding") only a judgement of the
        same source is one: while the switch is on a judgement that names a comment is none, after the way back one that
        names a record is none, so neither counts and the run is judged again or reviewed."""
        return next(
            (
                found
                for found in self.carry
                if found.run == run and (records is None or (found.record_id is not None) == records)
            ),
            None,
        )

    def scoped(self, records: bool) -> Scope | None:
        """The hub's scope of Review 1 of the head when it comes from the source `records` names (the switch
        `records_decide`): a scope of comments while the switch is on, or of records after the way back, is none for
        the job, which then reviews the whole diff (`_review_facts`)."""
        found = self.scope
        return found if found is not None and (found.record_id is not None) == records else None

    def write_of(self, kind: str, run: int | None = None) -> Write | None:
        """The hub's write of `kind` (and review run `run`) for the head, None while there is none."""
        return next((found for found in self.writes if found.kind == kind and found.run == run), None)

    def json(self, now: datetime) -> dict[str, Any]:
        return {
            **({"writes": [found.json() for found in self.writes]} if self.writes else {}),
            **({"merge_since": format_time(self.merge_since)} if self.merge_since is not None else {}),
            **({"limited": list(self.limited)} if self.limited else {}),
            **({"limited_since": format_time(self.limited_since)} if self.limited_since is not None else {}),
            **({"rerun_since": format_time(self.rerun_since)} if self.rerun_since is not None else {}),
            **({"silent_since": format_time(self.silent_since)} if self.silent_since is not None else {}),
            **({"conflict_given": True} if self.conflict_given else {}),
            **({"hidden_since": format_time(self.hidden_since)} if self.hidden_since is not None else {}),
            **({"rows_got": True} if self.rows_got else {}),
            **({"late_since": format_time(self.late_since)} if self.late_since is not None else {}),
            **({"late": self.late} if self.late is not None else {}),
            **({"hub_since": format_time(self.hub_since)} if self.hub_since is not None else {}),
            **({"stale_since": format_time(self.stale_since)} if self.stale_since is not None else {}),
            **({"stale_spans": _spans_json(self.stale_spans)} if self.stale_spans else {}),
            **({"ready_open": True} if self.ready_open else {}),
            **({"unread_since": format_time(self.unread_since)} if self.unread_since is not None else {}),
            **({"changes": list(self.changes)} if self.changes else {}),
            **({"fork_wait": True} if self.fork_wait else {}),
            **({"held_run": self.held_run} if self.held_run is not None else {}),
            **({"wait_until": format_time(self.wait_until)} if self.wait_until is not None else {}),
            **({"checks_since": format_time(self.checks_since)} if self.checks_since is not None else {}),
            **({"stuck_since": format_time(self.stuck_since)} if self.stuck_since is not None else {}),
            **({"endless": True} if self.endless else {}),
            **({"queue_place": self.queue_place} if self.queue_place is not None else {}),
            **({"queued_since": format_time(self.queued_since)} if self.queued_since is not None else {}),
            **({"heavy_rested": self.heavy_rested} if self.heavy_rested else {}),
            **({"base_since": format_time(self.base_since)} if self.base_since is not None else {}),
            **({"base_used": self.base_used} if self.base_used else {}),
            **({"base_names": list(self.base_names)} if self.base_names else {}),
            **({"total": self.total} if self.total != self.rounds else {}),
            **({"spent": self.spent} if self.spent else {}),
            **({"defective": True} if self.defective else {}),
            **({"repeats": self.repeats} if self.repeats is not None else {}),
            **({"arrived": format_time(self.arrived)} if self.arrived is not None else {}),
            **({} if self.taken is None else {"taken": [str(self.taken[0]), format_time(self.taken[1])]}),
            "step": self.step,
            "at": format_time(now),
            "repo": self.repo,
            "number": self.number,
            "head": self.head,
            "rounds": self.rounds,
            "tries": self.tries,
            "since": None if self.since is None else format_time(self.since),
            "closed_head": self.closed_head,
            "order": None if self.order is None else self.order.json(),
            "carry": [found.json() for found in self.carry],
            "own_review1": self.own_review1,
            "scope": None if self.scope is None else self.scope.json(),
            "reran": [list(item) for item in self.reran],
            "stale": self.stale,
            "lit": self.lit,
            "running": self.running,
            "running_since": None if self.running_since is None else format_time(self.running_since),
            "start_reason": self.start_reason,
            "start_code": self.start_code,
            "start_read": dict(self.start_read),
            "wait_reason": self.wait_reason,
            "wait_code": self.wait_code,
            "wait_read": dict(self.wait_read),
        }

    @staticmethod
    def of(value: Mapping[str, Any] | None) -> State:
        if not value:
            return State()
        since, order = value["since"], value["order"]
        carry = tuple(Carry.of(found) for found in value.get("carry") or ())  # none in a state before ADR-1468
        scope = value.get("scope")  # none in a state before ADR-1476
        given = None if order is None else Order.of(order)
        changes = tuple(int(item) for item in value.get("changes") or ())
        if value.get("changes_asked") is True and not changes:
            # stored before the requests had their IDs: it says only that one was ordered, not that a session got it
            changes = (UNNAMED,)
        if given is not None and given.reason == CHANGES_REQUESTED and order.get("requests") is None:
            # the job is that old as well, also in a state stored since: it came for the requests said to be ordered
            given = replace(given, requests=changes or (UNNAMED,))
            if given.delivered_at is None and not (given.rested or given.reoffered):
                changes = ()
        return State(
            reran=runs_of(value.get("reran")),  # a state stored before ADR-1467 has neither
            stale=int(value.get("stale") or 0),
            lit=bool(value.get("lit")),  # a state stored before ADR-1478 has none of these
            running=value.get("running"),
            running_since=None if value.get("running_since") is None else parse_time(value["running_since"]),
            start_reason=value.get("start_reason"),  # a state stored before the reason of `start` has none
            start_code=value.get("start_code"),
            start_read=read_facts_of(value.get("start_read")),
            writes=tuple(Write.of(found) for found in value.get("writes") or ()),  # none before the hub's writes
            wait_reason=value.get("wait_reason"),  # a state stored before the wait reasons has none
            wait_code=value.get("wait_code"),
            wait_read=read_facts_of(value.get("wait_read")),
            merge_since=None if value.get("merge_since") is None else parse_time(value["merge_since"]),
            limited=tuple(int(item) for item in value.get("limited") or ()),  # none of these before the hub leads
            limited_since=None if value.get("limited_since") is None else parse_time(value["limited_since"]),
            rerun_since=None if value.get("rerun_since") is None else parse_time(value["rerun_since"]),
            silent_since=None if value.get("silent_since") is None else parse_time(value["silent_since"]),
            conflict_given=value.get("conflict_given") is True,
            rows_got=value.get("rows_got") is True,
            late_since=None if value.get("late_since") is None else parse_time(value["late_since"]),
            late=value.get("late"),
            hub_since=None if value.get("hub_since") is None else parse_time(value["hub_since"]),
            stale_since=None if value.get("stale_since") is None else parse_time(value["stale_since"]),
            stale_spans=_spans_of(value),
            ready_open=value.get("ready_open") is True,
            unread_since=None if value.get("unread_since") is None else parse_time(value["unread_since"]),
            hidden_since=None if value.get("hidden_since") is None else parse_time(value["hidden_since"]),
            changes=changes,
            taken=(UUID(value["taken"][0]), parse_time(value["taken"][1])) if value.get("taken") else None,
            # a state stored before the field has the wait where `checks` names it
            fork_wait=value.get("fork_wait") is True
            or (value["step"] == CHECKS and value.get("wait_reason") == FORK_HEAD),
            held_run=value.get("held_run"),
            wait_until=None if value.get("wait_until") is None else parse_time(value["wait_until"]),
            # neither in a state stored before the one deadline of a head
            checks_since=None if value.get("checks_since") is None else parse_time(value["checks_since"]),
            stuck_since=None if value.get("stuck_since") is None else parse_time(value["stuck_since"]),
            endless=value.get("endless") is True,
            queue_place=value.get("queue_place"),
            queued_since=None if value.get("queued_since") is None else parse_time(value["queued_since"]),
            heavy_rested=int(value.get("heavy_rested") or 0),
            base_since=None if value.get("base_since") is None else parse_time(value["base_since"]),
            base_used=int(value.get("base_used") or 0),
            base_names=tuple(str(name) for name in value.get("base_names") or ()),
            total=int(value.get("total", value["rounds"])),  # none of these before ADR-4718
            spent=int(value.get("spent") or 0),
            defective=value.get("defective") is True,
            repeats=value.get("repeats"),
            arrived=None if value.get("arrived") is None else parse_time(value["arrived"]),  # none in an older state
            step=value["step"],
            repo=value["repo"],
            number=value["number"],
            head=value["head"],
            rounds=value["rounds"],
            tries=value["tries"],
            since=None if since is None else parse_time(since),
            closed_head=value["closed_head"],
            order=given,
            carry=carry,
            own_review1=value.get("own_review1") is True,
            scope=None if scope is None else Scope.of(scope),
        )


_REBUILT = ("changes", "changes_asked", "taken")
"""What `rebuilt` takes over whatever the head is, as far as each reads by itself."""
_REBUILT_OF_HEAD = (
    "carry",
    "scope",
    "own_review1",
    "conflict_given",
    "writes",
    "queued_since",
    "heavy_rested",
    "base_since",
    "base_used",
    "base_names",
    "arrived",
)
"""What `rebuilt` takes over for the head the unreadable state names, of the same pull request alone."""


def _names_another(value: Mapping[str, Any], facts: Facts) -> bool:
    """The unreadable state `value` names another pull request than `facts`; one without a repository or a number that
    reads may still be of this one."""
    repo, number = value.get("repo"), value.get("number")
    return (isinstance(repo, str) and repo != facts.repo) or (type(number) is int and number != facts.number)


def rebuilt(value: Mapping[str, Any], facts: Facts | None, now: datetime) -> State:
    """The state a pull request goes on from when its kept one, `value`, cannot be read
    (`agent_hub.coordinator.failing`, ADR-1417 addendum "One failing pull request stops no other"): the hub no longer
    knows which job the session got, so a review of the head may be running. The state is therefore the wait for that
    review, as after its delivered job: a result the hub holds moves it on at once, and only a run that has ended
    without one is started again (`_review`), so no review is ordered twice. Taken over is what reads by itself and no
    fact tells, and what belongs to the head (`_REBUILT_OF_HEAD`) only where the state names exactly this repository,
    number and head: two pull requests may have one head, and a state without its number may be of the other one.
    A head that waited for its red base is in `checks` again where its light checks are awaited, so that wait goes
    on over stale facts too (`_base_until`).

    The job `closing` no session got is lost with the state, so the head counts as not closed and the job comes again
    (as `_withdrawn`). Where the hub writes the closing comment, it comes again only when that write of this head was
    taken over, which keeps the hub from a second one (`_recorded`); without it - unreadable, empty or missing - the
    head stays closed. So does one whose state does not say which pull request it is of, unless the hub's closing record
    alone counts (`Facts.records_decide`): then no comment can come twice. The job `write_back` no session got comes
    again too: its write is to be given back.

    A head without a change is observed: no review is ordered for it (`_without_change`), so none is waited for. So is
    a head other than the one `value` names, or one it names for another pull request, while its changed files are not
    counted: no job was given for it. The same holds for the head a state of exactly this pull request only observed
    (`_only_observed`) while no review runs that may be for it, one the session started itself included
    (`_own_review`), also while it waits for a device. A state that does not say which pull request it is of
    may be of this one, so a review of its head may run. Without facts it is the start."""
    if facts is None:
        return State()
    head = value.get("head") == facts.head
    same = head and (value.get("repo"), value.get("number")) == (facts.repo, facts.number)
    maybe = head and not _names_another(value, facts)  # `same`, or a state that does not say of which one it is
    closes = same or (maybe and not facts.records_decide)
    empty = State(repo=facts.repo, number=facts.number, head=facts.head, since=now).json(now)
    kept: dict[str, Any] = {}
    for key in (*_REBUILT, *(_REBUILT_OF_HEAD if same else ())):
        if key in value:
            try:
                State.of({**empty, key: value[key]})
            except Exception:  # whatever is wrong with it, it is not taken over
                continue
            kept[key] = value[key]
    found, order = value.get("rounds"), value.get("order")
    rounds = found if type(found) is int else 0
    total = value.get("total")  # the rounds of the whole pull request go on too (ADR-4718); none kept: `rounds`
    ungiven: Mapping[str, Any] = {}
    if isinstance(order, Mapping) and order.get("delivered_at") is None:
        ungiven = order
    unnamed = bool(ungiven.get("light"))
    taken = State.of({**empty, **kept})
    written = taken.write_of(CLOSING_COMMENT)
    # a job names `hub` only where the hub writes the comment (`Order.json`), whatever stands there now
    lost = ungiven.get("kind") == CLOSING and (
        "hub" not in ungiven or (written is not None and written.head == facts.head)
    )
    state = replace(
        taken,
        rounds=rounds,
        total=total if type(total) is int else rounds,
        closed_head=closes and value.get("closed_head") is True and not lost,
        ready_open=same and value.get("ready_open") is True,
        lit=same and value.get("lit") is True and not unnamed,
        tries=1,
    )
    if ungiven.get("kind") == WRITE_BACK:
        state = replace(state, writes=_not_given(state.writes, ungiven.get("reason"), ungiven.get("run")))
    tied = facts.reviewing_since if facts.leads else facts.helper_busy_since
    reviews = tied is not None or _own_review(facts, 1) is not None  # as `_review_running` reads them
    given = maybe and not (same and not reviews and _only_observed(value))  # a review of this head may run
    if facts.unchanged or not (given or facts.change_read):
        return replace(state, step=OBSERVE, tries=0)
    first = _carried(facts, state, 1)
    if first is None or first.result != NO_DEFECT:
        return replace(state, step=REVIEW_1)
    # Review 2 may run only where the machine could have ordered it: Review 1 is clean and no light check is awaited -
    # or was awaited then, though one runs again now. A review older than the result of the Review 1 the head counts, a
    # carried one too, is that run itself
    runs = _of_run(replace(facts, review1=first), 2, facts.reviewing_since) is not None
    if runs or (maybe and _second_given(value)) or not _light_open(facts, state, {1: first, 2: None}):
        return replace(state, step=REVIEW_2)
    return replace(state, step=REVIEW_1 if state.base_since is None else CHECKS)


def _only_observed(value: Mapping[str, Any]) -> bool:
    """Whether the unreadable state `value` says that its head was observed and nothing in it names a job or a run of a
    review (`rebuilt`): an unread order, run or count of starts may stand for one, and `State.held_run` names a run
    that held the first job."""
    signs = ("order", "running", "tries", "held_run")
    return value.get("step") == OBSERVE and not any(value.get(key) for key in signs)


def _not_given(writes: tuple[Write, ...], kind: object, run: object) -> tuple[Write, ...]:
    """The writes of the head with the one of a job `write_back` no session got, named by its `kind` and review run, as
    not given back yet: `_given_back` orders the job again."""
    return tuple(replace(item, back=False) if (item.kind, item.run) == (kind, run) else item for item in writes)


def _second_given(value: Mapping[str, Any]) -> bool:
    """Whether the unreadable state `value` says anywhere that Review 2 of its head was ordered (`rebuilt`)."""
    order = value.get("order")
    kind = order.get("kind") if isinstance(order, Mapping) else None
    return REVIEW_2 in (value.get("step"), kind) or value.get("running") == 2


def runs_of(value: object) -> Runs:
    """Runs as the driver state keeps them (`[[run id, attempt], ...]`); none for a missing value."""
    if not isinstance(value, list):
        return ()
    return tuple((int(item[0]), int(item[1])) for item in value)


def _spans_json(spans: Spans) -> list[list[str]]:
    """`State.stale_spans` as the driver state keeps it."""
    return [[format_time(start), format_time(end)] for start, end in spans]


def _spans_of(value: Mapping[str, Any]) -> Spans:
    """`State.stale_spans` of a kept driver state; one stored while they were a single span names it `stale_span`."""
    before = value.get("stale_span")
    kept = value.get("stale_spans") or ([] if before is None else [before])
    return tuple((parse_time(start), parse_time(end)) for start, end in kept)


MakeId = Callable[[], UUID]


def read_facts_of(value: object) -> ReadFacts:
    """The failed read as the driver state keeps it (`State.start_read`, a flat object); none for a state stored before
    it or a value of another shape."""
    if not isinstance(value, Mapping):
        return ()
    return tuple(sorted((str(key), item) for key, item in value.items() if isinstance(item, (str, int))))


Why = tuple[str | None, str | None, ReadFacts]
"""Why the hub keeps no pull request of the task, its code and the failed read behind it (`State.start_reason`,
`State.start_code`, `State.start_read`)."""
NO_WHY: Why = (None, None, ())


def decide(facts: Facts | None, state: State, now: datetime, make_id: MakeId, why: Why = NO_WHY) -> State:
    """The next driver state (module docstring); without facts the start with `why`, why the hub has none: a new reason
    or code is a new start, a changed failed read alone only updates `State.start_read`. While the hub leads, a wait
    of an open pull request always names its reason (`_named`), and a late start is an error (`_lateness`); every other
    decision ends that error, so it never stays after the hub stopped leading the head."""
    state = replace(state, wait_until=None, endless=False)  # this decision names them again while they still hold
    if state.waiting and cast(Order, state.order).kind == QUICK:
        state = _anew(_withdrawn(state), now)  # ordered before ADR-3486: Review 1 waits for no quick checks
    if facts is not None and facts.rested is not None and state.taken is not None and facts.rested > state.taken[1]:
        state = replace(state, taken=None)  # the turn the job began is over
    state = _requested(facts.requests if facts is not None and facts.hold_read else None, state)
    if facts is None or not facts.leads or not facts.open:
        decided = _decide(facts, state, now, make_id, why)
        return replace(decided, late_since=None, late=None, unread_since=None, repeats=None)
    earlier = state.order
    if state.wait_reason in _ANEW or (state.wait_reason == TURN_OPEN and facts.turn_ended):
        state = _waiting(state, NO_WHY)  # this decision names it again while it still holds
    own_turn = not facts.turn_ended
    may_write = own_turn or facts.mixed
    if own_turn and _finished_in_turn(facts, state, now):
        facts = replace(facts, turn_ended=True)
    decided = _parked(_decide(facts, state, now, make_id, why), may_write, now)
    order = decided.order
    if order is not None and (earlier is None or earlier.id != order.id):
        given = decided.conflict_given or order.kind == CONFLICT
        decided = replace(decided, order=replace(order, leads=True), conflict_given=given)
    unread = facts.review2_unread and facts.review2 is None
    decided = replace(decided, unread_since=(decided.unread_since or now) if unread else None)
    named = _named(facts, decided, now)
    if named.wait_reason not in (BASE_RED, TURN_OPEN):  # an open turn decides nothing: that wait goes on
        named = _base_over(named, now)
    return _repeating(facts, _lateness(facts, named, now))


def _repeating(facts: Facts, state: State) -> State:
    """While the hub leads, whether a review of the head found defects (`State.defective`, kept for the head after it,
    until a newer review of the same head is clean) and what repeats without an end (`_repeats`)."""
    results = {review.result for review in (facts.review1, facts.review2) if review is not None}  # each run's newest
    clean = results == {NO_DEFECT} and not facts.review2_unread
    defective = DEFECTS in results or (state.defective and not clean)
    return replace(state, defective=defective, repeats=_repeats(state))


def _repeats(state: State) -> str | None:
    """What repeats without an end in the decided `state` of a hub that leads, one of `REPEATS` (module docstring,
    "Rounds that do not end"); nothing at a finished head, which converged."""
    if state.total >= ROUNDS and state.step != DONE:
        return MANY_ROUNDS
    order = state.order
    again = order is not None and STEP_OF.get(order.kind) == state.step and order.rested >= AGAIN_SHOWN
    return JOB_AGAIN if again else None


def _requested(stand: tuple[int, ...] | None, state: State) -> State:
    """The state with the requests for changes a session got the job of (`State.changes`). Only the job of the step
    `asked` counts: one the state still holds in a later step is over, and what it came for may be gone. What no longer
    stands (`stand`, None while the hub could not read it) is forgotten here, also while nothing is decided because the
    session's turn runs: the next request is then a new one, and a job without a request left is over (`_cause_over`).
    The first facts that name the requests name an `UNNAMED` one as well: the oldest of them, since a session got one
    job for it and another reviewer may have asked since; a job no session got yet comes for all of them."""
    asks = state.step == ASKED and state.order is not None and state.order.reason == CHANGES_REQUESTED
    order = state.order if asks else None
    given = order is not None and order.delivered_at is not None
    changes, requests = set(state.changes), set(() if order is None else order.requests)
    if stand and UNNAMED not in stand:
        oldest = {min(stand)}
        if UNNAMED in changes:
            changes = changes - {UNNAMED} | oldest
        if UNNAMED in requests:
            requests = oldest if given else set(stand)
    if given:
        changes |= requests
    if stand is not None:
        changes &= set(stand)
        requests &= set(stand)
    state = replace(state, changes=tuple(sorted(changes)))
    return state if order is None else replace(state, order=replace(order, requests=tuple(sorted(requests))))


def _finished_in_turn(facts: Facts, state: State, now: datetime) -> bool:
    """The session finished the head although its turn on the pull request runs (module docstring, "The hub leads"): the
    head has no Review 1 and no job, and the session waits for a test run or the checks of it (`Facts.testing`), or its
    turn holds the head no longer (`_own_turn_until`)."""
    if facts.review1 is not None:
        return False
    if facts.head != state.head:
        return facts.testing
    return state.step in (OBSERVE, QUICK) and (facts.testing or now > _own_turn_until(facts, state))


def _own_turn_until(facts: Facts, state: State) -> datetime:
    """Until when the main session's own turn holds a head without a Review 1: `OWN_TURN_WAIT` after the head came and
    after the newest operation of the session that writes a head, at the latest `AUTHOR_WAIT` after the head came; until
    then while a subagent may still build the head (`Facts.building`)."""
    since = cast(datetime, state.since)
    if facts.building:
        return since + AUTHOR_WAIT
    return min(max(since, facts.wrote_at or since) + OWN_TURN_WAIT, since + AUTHOR_WAIT)


def _parked(state: State, may_write: bool, now: datetime) -> State:
    """The state with whether its undelivered job waits for the end of the session's turn (`Order.parked`): while that
    turn is or may be on this pull request (`may_write`: `Facts.turn_ended`, `Facts.mixed`), every job but a review,
    since two would write the head at once. Once the turn ended the job is offered (`Order.offered`)."""
    order = state.order
    if order is None or order.delivered_at is not None:
        return state
    parked = may_write and order.kind not in (REVIEW_1, REVIEW_2)
    if order.parked == parked:
        return state
    offered = None if parked else now
    return replace(state, order=replace(order, parked=parked, waited=order.waited or parked, offered=offered))


def _decide(facts: Facts | None, state: State, now: datetime, make_id: MakeId, why: Why) -> State:
    """`decide` without the names of the waits only a hub that leads names."""
    if facts is None:
        return _started(state, why)
    if not facts.open:
        return _closed(state, now)
    state = _base_known(facts, _observed(facts, state, now))
    was_hidden = state.hidden_since is not None
    if was_hidden and not hidden(facts, state):
        state = _waiting(replace(state, hidden_since=None), NO_WHY)  # the facts are fresh again, or a session got it
    state = _unstuck(facts, state)
    if state.waiting:
        state = _undelivered(facts, state, now, was_hidden=was_hidden)
    elif facts.gone or facts.lost:
        state = _interrupted(facts, state, now, make_id)
    if not facts.turn_ended and state.wait_reason is not None and not state.waiting:
        # a wait without a job whose session's turn runs: nothing is decided now, so the reason before may not hold
        state = _waiting(state, (TURN_OPEN, None, ()), _turn_until(facts, state))
    freed = _freed(facts, state, now)
    if freed is not None:
        return _head(facts, freed, now, make_id)
    if state.waiting or not (facts.turn_ended or _urgent(facts, state)):
        return state
    if state.step == ASKED and not (_asked_out(facts, state) or _cause_over(facts, state)):
        return _rested(facts, state, now, make_id) or state
    return _head(facts, state, now, make_id)


def _undelivered(  # noqa: PLR0911 - one answer per reason, in the order of the list below
    facts: Facts, state: State, now: datetime, *, was_hidden: bool
) -> State:
    """The state with a job no session got yet, by the first reason of this list that holds:

    1. an outdated review job, or a question whose cause is over: the head is observed anew;
    2. a review the session started itself (`_beside`): the review job is withdrawn;
    3. a merge request (`_merges_again`): the job for a merge that did not come is withdrawn;
    4. the retry of a job `rerun` has shown (`_rerun_over`): the job is over;
    5. a review found defects (`_defective`): a job `rerun` offered again after its loss, or hidden now or until now
       (`was_hidden`), is withdrawn, whether its run is proven red by now or not. One on offer for the first time stays;
    6. every light check passed (`_checks_passed`): a job for a red light check offered again after its loss is
       withdrawn, as `_interrupted` offers none then. One on offer for the first time stays;
    7. the facts do not prove what the job asks for (`hidden`): it waits for them (`_hiding`);
    8. the head no longer waits for its rows alone (`_rows_over`): their job is withdrawn;
    9. else it is on offer, with today's facts (`_renewed`).

    A new head dropped the job before (`_observed`); a conflict and migrations that no longer fit take its place after
    (`_freed`)."""
    order = cast(Order, state.order)
    if (facts.records and outdated(order)) or (state.step == ASKED and _cause_over(facts, state)):
        return _anew(_withdrawn(state), now)
    if _beside(facts, order):
        # observed again since the job was ordered: the review that runs holds the run's first job now
        # and stands for this start of the run, so the starts before it still count (`_first_tries`)
        return replace(_withdrawn(state), step=OBSERVE, since=order.at, tries=max(state.tries - 1, 0))
    if _merges_again(facts, state, order, now):
        done = _step(_withdrawn(state), DONE, now)
        return replace(done, hub_since=order.hub_since, stale_spans=state.stale_spans)
    if _rerun_over(facts, order):
        # its retry has shown, so a session had the job, also on its first offer (a confirmation can be lost), or nobody
        # needs it any more, as its runs passed or another check is red beside them: that counts as the delivery, as in
        # `_unconfirmed`. The job is not withdrawn, which would forget the head's one retry (`State.reran`)
        return replace(state, order=replace(order, delivered_at=order.at))
    unproven = was_hidden or hidden(facts, state)
    if order.kind == RERUN and (order.reoffered or unproven) and _defective(facts):
        # the review the job left running keeps its tries (`_retried`); the head is replaced, so it gets no other retry
        gone = _step(_withdrawn(state), CHECKS, state.hidden_since or now)
        return replace(gone, tries=state.tries, reran=state.reran)
    if order.reoffered and _checks_passed(facts, order):
        return _step(_withdrawn(state), CHECKS, now)
    if hidden(facts, state):
        return _hiding(facts, state, now)
    if _rows_over(facts, state):
        return _step(_withdrawn(state), CHECKS, now)
    return _on_offer(facts, state, now)


def _on_offer(facts: Facts, state: State, now: datetime) -> State:
    """The state whose undelivered job is on offer, or hidden, as today's facts say it (`_renewed`)."""
    return _unconfirmed(facts, replace(state, order=_renewed(facts, cast(Order, state.order))), now)


def _merges_again(facts: Facts, state: State, order: Order, now: datetime) -> bool:
    """Whether the undelivered job `order` of `state` is withdrawn for a merge request, since its session would push a
    new head under that merge: the hub leads, the job is `NOT_MERGED`, its `CHECKS_WAIT` is not over
    (`Order.hub_since`), and a merge request waits or runs (`Facts.merging`) or the newest one ended within the last
    `HUB_WAIT`, its end counted later by the time the facts were stale after it (`_lost`). Whether that request began
    after the job is not asked: the hour of an end known when the job was ordered was over by then (`_finished`), and
    stale time since moved both alike. Once `CHECKS_WAIT` is over, a request that goes on keeps the job."""
    if not facts.leads or order.reason != NOT_MERGED or order.hub_since is None:
        return False
    ended = _lost(state, facts.merge_ended)
    within = facts.merging or (ended is not None and now <= ended + HUB_WAIT)
    return within and now <= order.hub_since + CHECKS_WAIT


def _started(state: State, why: Why) -> State:
    """The start of a task without facts, with `why` (`decide`)."""
    reason, code, read = why
    if state.step == START and (state.start_reason, state.start_code) == (reason, code):
        return state if state.start_read == read else replace(state, start_read=read)
    fresh = State(rounds=state.rounds, total=state.total, taken=state.taken)
    return replace(fresh, start_reason=reason, start_code=code, start_read=read)


def _closed(state: State, now: datetime) -> State:
    """The pull request is no longer open (module docstring, point 1)."""
    if state.step == CLOSED:
        return state
    return replace(
        state,
        step=CLOSED,
        order=None,
        hidden_since=None,
        since=now,
        start_reason=None,
        start_code=None,
        start_read=(),
        wait_reason=None,
        wait_code=None,
        wait_read=(),
        wait_until=None,
        held_run=None,
        queue_place=None,
    )


def _observed(facts: Facts, state: State, now: datetime) -> State:
    """The state of the open pull request's current head (module docstring, points 1, 2 and 4a)."""
    if state.step == CLOSED:
        state = State(taken=state.taken)  # reopened: the machine starts over
    if facts.head != state.head or facts.repo != state.repo or facts.number != state.number:
        # a head pushed out of the quick checks counts a round as well: they would otherwise repeat without a bound
        pushed = state.step == QUICK and not state.waiting
        # migrations repaired before the head's reviews are no way out of its rounds of fixes: these go on
        asked = state.step == ASKED and not (state.order is not None and _before_reviews(state.order))
        rounds = 0 if asked else state.rounds + pushed
        same = (facts.repo, facts.number) == (state.repo, state.number)
        # a head pushed for the defects of a review without a job of its own (the review job said to repair them) counts
        # in the total alone: the rounds bound the machine's own jobs, and a converged head still gets those (ADR-4718);
        # so does one pushed for the job for migrations, which counts no round itself
        again = state.defective or _migrated(state)
        counted = pushed or (same and facts.leads and again and state.spent == 0)
        total = (state.total if same or state.number is None else 0) + counted
        fresh = State(step=OBSERVE, repo=facts.repo, number=facts.number, head=facts.head, rounds=rounds, since=now)
        state = replace(fresh, changes=state.changes if same else (), taken=state.taken, total=total, arrived=now)
    if facts.stale > state.stale:
        state = replace(state, stale=facts.stale)  # kept for the measurement of ADR-1467, whatever the step
    if facts.mergeable == CLEAN and state.conflict_given:
        state = replace(state, conflict_given=False)  # that conflict is over: a later one of the head is a new one
    state = _fresh(facts, state, now)
    # point 4a: also while the turn runs or the head awaits a judgement
    return state if facts.mergeable == UNKNOWN else _merge_known(state)


def _migrated(state: State) -> bool:
    """A session got the job for the migrations of the head (`MIGRATIONS`), also where it was ordered again since and
    no session has it yet: the next head is the repair (`_observed`)."""
    order = state.order
    if state.step != ASKED or order is None or order.reason != MIGRATIONS:
        return False
    return order.delivered_at is not None or order.rested > 0


def _fresh(facts: Facts, state: State, now: datetime) -> State:
    """The state with since when the facts of the finished head are stale (`State.stale_since`). While they are, the hub
    makes neither its Ready nor its merge, so the first fresh facts move the start of its hour (`State.hub_since`) by
    that time, and the ends that start the hour again as well (`State.stale_spans`, `_lost`). The start the job
    `NOT_MERGED` keeps (`Order.hub_since`) moves in the same way, so the time left for a merge request that takes the
    job back is one of fresh facts as well (`_merges_again`), also when a session had the job in between; the stale
    times since the job are kept beside it, for a merge request that ended during one of them."""
    job = state.order if state.step == ASKED else None
    due = None if job is None else job.hub_since
    if facts.leads and facts.checks_stale and (state.step == DONE or due is not None):
        return replace(state, stale_since=state.stale_since or now)
    if state.stale_since is None:
        return state
    spans = (*_spans(facts, state.stale_spans), (state.stale_since, now))
    if job is not None and due is not None:
        moved = replace(job, hub_since=due + (now - state.stale_since))
        return replace(state, order=moved, stale_since=None, stale_spans=spans)
    if state.hub_since is None:
        return replace(state, stale_since=None)
    since = state.hub_since + (now - state.stale_since)
    return replace(state, hub_since=since, stale_since=None, stale_spans=spans)


def _spans(facts: Facts, spans: Spans) -> Spans:
    """The `spans` with neighbours as one where no known end of a check run or merge request lies between them, so
    their number stays small whatever the time: such an end counts later by the sum of both or by none of them, and one
    to come is after both. The one span ends with the later of the two and is as long as both."""
    ends = [at for at in (facts.checked_at, facts.merge_ended) if at is not None]
    kept: list[tuple[datetime, datetime]] = []
    for start, end in spans:
        if kept and not any(kept[-1][0] < at < end for at in ends):
            first = kept.pop()
            kept.append((start - (first[1] - first[0]), end))
        else:
            kept.append((start, end))
    return tuple(kept)


def _lost(state: State, at: datetime | None) -> datetime | None:
    """The end `at` of a check run or merge request, later by the time the facts were stale after it
    (`State.stale_spans`); one while they were stale counts from the first fresh pass."""
    if at is None:
        return None
    return at + sum((max(end - max(start, at), timedelta()) for start, end in state.stale_spans), timedelta())


def _urgent(facts: Facts, state: State) -> bool:
    """While the hub leads, a job the machine orders although the session's turn runs (module docstring, "The hub
    leads"): a conflict that has no job yet, and Review 2 of a head whose own Review 1 is clean and whose light checks
    it no longer waits for (`_light_open`), outside the steps whose job is still compared (`HELD_STEPS`). The session
    gets the review at once and the conflict when its turn ends (`Order.parked`); a new head drops it."""
    if not facts.leads:
        return False
    if facts.mergeable == "conflict":
        return not _fixing(state, CONFLICT) and (state.step != ASKED or _asked_out(facts, state))
    clean = facts.review1 is not None and facts.review1.result == NO_DEFECT
    first = facts.review2 is None and state.step not in HELD_STEPS | {REVIEW_2} and state.running is None
    if not (clean and first and _merge_open(facts)):
        return False
    return not _light_open(facts, state, {1: facts.review1, 2: None})


def _overtakes(facts: Facts, state: State) -> bool:
    """While the hub leads, a conflict that has no job yet takes the place of the head's own job no session got yet
    (module docstring, "The hub leads"): the merge of the base brings a new head, which that job would not be for. Not
    while auto-fix repairs the conflict or the head has no change, which give no conflict job."""
    if not facts.leads or facts.mergeable != "conflict":
        return False
    return not (facts.unchanged or facts.fix_open) and _urgent(facts, state)


def _freed(facts: Facts, state: State, now: datetime) -> State | None:
    """The state without the head's own job no session got yet, where another job takes its place: a conflict, which
    never waits behind it (`_overtakes`), or migrations that do not fit the base (`_unfit_first`). None where the job
    stays, and for a state without one."""
    if state.waiting and _overtakes(facts, state):
        return _withdrawn(state)
    return _unfit_first(facts, state, now)


def _before_reviews(order: Order) -> bool:
    """The job for migrations that do not fit the base, given before the review run it names (`_unfit`)."""
    return order.reason == MIGRATIONS and order.run is not None


def _unfit(facts: Facts, state: State, reviews: Mapping[int, Review | None], now: datetime) -> int | None:
    """While the hub leads, the review run the head lacks while its migrations do not fit the tip of the base
    (`Facts.unfit`), so their job comes before it: the repair is a new head, which would lose that review (module
    docstring, "The hub leads"). None where the head's other work comes first: findings and a fix job on its way bring a
    new head themselves, a review that runs ends first, and the author still writes. None as well for a head with both
    reviews, whose job comes when it is finished (`_finished`)."""
    if not facts.leads or facts.unfit is not True or state.step == FIXING:
        return None
    run = next((run for run in (1, 2) if (found := reviews[run]) is None or found.result != NO_DEFECT), None)
    if run is None or (run == 2 and facts.review2_unread):
        return None
    review = reviews[run]
    if review is not None and review.result == DEFECTS:
        return None
    kept = state.step == (REVIEW_1 if run == 1 else REVIEW_2)
    began = _began(state) if kept else state.running_since if state.running == run else None
    if began is not None and (review is None or review.at < began):
        # as in `_review`: a subagent that waits for a device has the run as well, and its time begins with its turn
        within = _waits_device(facts, run) or now - _run_from(facts, run, began) <= REVIEW_WAIT
        if within and not _run_ended(facts, run, began, now, _refusals(state)):
            return None
    return None if _review_running(facts, state, run, now) or (run == 1 and _authored(facts, state, now)) else run


def _unfit_first(facts: Facts, state: State, now: datetime) -> State | None:
    """The state without its review job, its job for the rows of the heavy runs or its hidden job `rerun` (`hidden`) no
    session got yet, where the job for its migrations takes the place (`_unfit`); None where it does not."""
    if not facts.unfit or not state.waiting or facts.mergeable == "conflict":
        return None
    order = cast(Order, state.order)
    unproven = order.kind == RERUN and hidden(facts, state)
    if order.kind not in (REVIEW_1, REVIEW_2) and not (rows_job(order) or unproven):
        return None
    anew = _anew(_withdrawn(state), now)
    if _without_change(facts, anew, now) or _unfit(facts, anew, _reviews_of(facts, anew, now)[1], now) is None:
        return None
    return anew


def _beside(facts: Facts, order: Order) -> bool:
    """While the hub leads, a review the session started itself (`Facts.own_review_since`) is the one the undelivered
    review job `order` asks for: hub and session acted at the same time, so the job is withdrawn and no second review of
    the head starts. Only one started within `DELIVERY_BOUND` before the job or after it: an older one was known when
    the job was ordered, whose text says whether that review answers it (`texts.OWN_REVIEW`)."""
    if order.kind not in (REVIEW_1, REVIEW_2):
        return False
    own = _own_review(facts, cast(int, order.run))
    return own is not None and own > order.at - DELIVERY_BOUND


def _own_review(facts: Facts, run: int) -> datetime | None:
    """When the review the session started itself was created (`Facts.own_review_since`) that can be review run `run`
    (`_of_run`), None without one."""
    return _of_run(facts, run, facts.own_review_since) if facts.leads else None


def _of_run(facts: Facts, run: int, created: datetime | None) -> datetime | None:
    """`created`, when a review that runs was created, if it can be review run `run`, else None. The hub knows no run
    of a review, but Review 2 starts only after the result of Review 1: one that is older is the head's Review 1, whose
    subagent may run on after its result."""
    if created is None or (run == 2 and facts.review1 is not None and created <= facts.review1.at):
        return None
    return created


def _newest_of_run(facts: Facts, run: int) -> bool:
    """The review `Facts.review_waits` and `Facts.review_began` speak of can be review run `run` (`_of_run`), by its
    creation (`Facts.review_created`). True as well while the hub does not lead, or knows no creation of it."""
    created = facts.review_created
    return not facts.leads or created is None or _of_run(facts, run, created) is not None


def _waits_device(facts: Facts, run: int) -> bool:
    """The review that can be review run `run` waits for a device (`Facts.review_waits`). A Review 1 left over after its
    result may never get one, and holds nothing of Review 2."""
    return facts.review_waits and _newest_of_run(facts, run)


def _rows_over(facts: Facts, state: State) -> bool:
    """The state's job is one for the rows of the heavy runs, and the head no longer waits for these alone: a light
    check runs again or went red, the verdict on the rows did not read, or they are complete. That job starts heavy
    runs, and no heavy run starts before fully green light checks (ADR-3478), so no session gets it then: one that waits
    is withdrawn (`_decide`), unless the facts are only stale (`hidden`), and one a session got is not offered again
    (`_interrupted`, `_checking`)."""
    order = state.order
    return order is not None and rows_job(order) and facts.ci != ROWS_OPEN


def hidden(facts: Facts, state: State) -> bool:
    """The state's job no session got yet is one the hub's facts of the head do not prove now. For the rows of the heavy
    runs the facts are stale (`Facts.checks_stale`): they prove neither that the head still waits for its rows alone nor
    that it no longer does. For a job `rerun` nobody knows what became of its runs (`_proven`): GitHub starts the
    newest attempt once more, so a session that got the job then could start a third one; it is hidden only until the
    wait for that proof is over (`Order.unproven`, `_rerun_hidden`). No device gets the job
    (`store.rows_waited`) and no session is started for it (`store._one_wake`), but it stays the same job. Withdrawn, it
    came back as a new one, and the hour of ADR-3370 (`TAKE_WAIT`) and the growing waits between two starts
    (`start_wait`) and two hints (`retold`) began again with every push to the base branch."""
    if not state.waiting:
        return False
    order = cast(Order, state.order)
    if order.kind == RERUN:
        return not (order.unproven or _proven(facts, order))
    return facts.checks_stale and rows_job(order)


def proves(order: Order, proven_at: datetime | None, built_at: datetime | None) -> bool:
    """Facts that prove GitHub's state until `proven_at` (`Facts.proven_at`), were built at `built_at`
    (`Facts.built_at`) and name a run of the undelivered job `rerun` as red prove that its retry is still to come. For
    one offered again after its session was lost only facts from after that offer do: the session may have started the
    retry just before it was lost, and GitHub's events come late. Where GitHub sends nothing, as at night, `proven_at`
    stands still, so facts built `RERUN_WAIT` after the offer do as well: the event of such a retry came by then."""
    if order.reoffered == 0 or (proven_at is not None and proven_at >= order.at):
        return True
    return built_at is not None and built_at >= order.at + RERUN_WAIT


def stands(order: Order, ci: str, rerun: Runs, times: tuple[datetime | None, datetime | None], *, unread: bool) -> bool:
    """The device may get the undelivered job `rerun` by facts a pass may not have seen yet (`store.rows_waited`): its
    checks `ci`, its runs to re-run `rerun` (`Facts.rerun`, `unread`: `Facts.rerun_unread`) and their `times`
    (`proves`). Every run the job names must be red still: the prompt names them all, so one of which only a part is
    red waits for the pass that takes the others out (`_renewed`). While nobody knows the attempts it stands only once
    its wait for the proof is over (`Order.unproven`)."""
    if not _known(ci, unread=unread):
        return order.unproven
    red = ci == "failure" and bool(order.runs) and set(order.runs) <= set(rerun)
    return red and (order.unproven or proves(order, *times))


def _proven(facts: Facts, order: Order) -> bool:
    """The hub knows what became of the runs of the undelivered job `rerun`: one is still red (`proves`), or none is,
    which no later event takes back (`_rerun_over`)."""
    proof = proves(order, facts.proven_at, facts.built_at)
    return _checks_known(facts) and (proof or not _still_red(facts, order))


def _hiding(facts: Facts, state: State, now: datetime) -> State:
    """The state whose job the facts hide (`hidden`); a job `rerun` waits by `_rerun_hidden`. The job for the rows waits
    with the read reason of the stale facts (`Facts.wait`), at most
    `CHECKS_WAIT` after the first pass that saw it hidden. Then it is withdrawn, and the head is in the step `checks` as
    if it had waited there all that time, whose end is the job `ask` (`_checking`), so facts nobody can read hold no
    pull request without an end, that of a fork included: the order of the job ended its `fork_wait` (`_order`).
    While a turn of the session runs, `checks` waits for its end first (`_decide`). Fresh facts end the wait, and the
    job is listed again."""
    if cast(Order, state.order).kind == RERUN:
        return _rerun_hidden(facts, state, now)
    since = state.hidden_since or now
    if now - since > CHECKS_WAIT:
        return _waiting(_step(_withdrawn(state), CHECKS, since), facts.wait)
    state = _unconfirmed(facts, state, now)
    return _waiting(replace(state, hidden_since=since), facts.wait, since + CHECKS_WAIT)


def _rerun_hidden(facts: Facts, state: State, now: datetime) -> State:
    """The state whose job `rerun` no session got waits, as `rerun_pending`, until the hub knows what became of its runs
    (`hidden`): one that is red is offered then, and else the job is over (`_rerun_over`). It waits
    at most `CHECKS_WAIT` after the first pass that saw it hidden, as in `_hiding`, however long the head waited for its
    checks before, and while the hub leads `LIGHT_WAIT` where nothing makes the checks green by itself (`_stuck`). Then
    the job is on offer without that proof (`Order.unproven`), until a pass has it: only after such a
    pass the time begins anew, so stale facts alone never move that end. A hidden job names only its runs that are still
    red as well (`_renewed`): one that passed meanwhile is never retried once the other is proven. While the
    facts name a run as red and only their time is missing (`proves`), the named end is the one of that time: usable
    facts are built `RERUN_WAIT` after the offer at the latest `FACTS_AGE` later."""
    since = state.hidden_since or now
    state = replace(state, hidden_since=since)
    until = since + CHECKS_WAIT
    if facts.leads and _stuck(facts):
        state = replace(state, stuck_since=state.stuck_since or now)
        until = min(until, cast(datetime, state.stuck_since) + LIGHT_WAIT)
    if now > until:
        order = replace(cast(Order, state.order), unproven=True)
        state = replace(state, order=order, hidden_since=None, stuck_since=None)
        return _on_offer(facts, _waiting(state, NO_WHY), now)
    if _checks_known(facts):  # hidden for the time of the facts alone
        until = min(until, cast(Order, state.order).at + RERUN_WAIT + FACTS_AGE)
    return _waiting(_on_offer(facts, state, now), (RERUN_PENDING, None, ()), until)


def rows_job(order: Order) -> bool:
    """Whether `order` is the job for the rows of the heavy runs (`Order.reason` `ROWS_OPEN`)."""
    return order.kind == FIX_CHECKS and order.reason == ROWS_OPEN


def _had_rows(state: State) -> bool:
    """Whether a session got the job for the rows of the heavy runs of this head, in any of its deliveries."""
    order = state.order
    if order is None or not rows_job(order):
        return state.rows_got
    return state.rows_got or order.delivered_at is not None or (order.rested, order.reoffered) != (0, 0)


def _withdrawn(state: State) -> State:
    """The state without its job no session got (`_overtakes`), and without what the head remembers of that job: when
    the conflict ends without a new head, the job comes again. A fix job offered again keeps its round: a session got it
    before. So does the job for the rows of the heavy runs, also as a new order after one a session got
    (`State.rows_got`)."""
    order = cast(Order, state.order)  # `waiting`: the state holds a job
    back = order.kind == WRITE_BACK
    unused = order.kind in (FIX_REVIEW, FIX_CHECKS) and (order.rested, order.reoffered) == (0, 0)
    had_rows = _had_rows(state)
    if rows_job(order):
        unused = not had_rows
    writes = tuple(replace(item, back=False) if back and item.kind == order.reason else item for item in state.writes)
    return replace(
        state,
        order=None,
        hidden_since=None,
        lit=state.lit and not order.light,
        closed_head=state.closed_head and order.kind != CLOSING,
        reran=() if order.kind == RERUN else state.reran,
        rounds=state.rounds - unused,
        total=max(state.total - unused, 0),
        spent=max(state.spent - unused, 0),
        rows_got=had_rows,
        writes=writes,
    )


def _asked_out(facts: Facts, state: State) -> bool:
    """While the hub leads, a conflict ends the question to the person about a review without a result or checks that
    did not finish: the merge of the base brings a new head, whose steps start again."""
    reason = None if state.order is None else state.order.reason
    return facts.leads and facts.mergeable == "conflict" and reason in _CONFLICT_ENDS


_CONFLICT_ENDS = (NO_VERDICT, CHECKS_REASON, *JOB_HOLDS, NOT_MERGED)
"""The reasons of a question to the person that a conflict ends (`_asked_out`)."""


def _cause_over(facts: Facts, state: State) -> bool:
    """While the hub leads, what the job `ask` came for is there by now, without a new head: the checks of the head
    ended, also with rows of the heavy runs still open (`ROWS_OPEN`), checks that could not turn green by themselves
    run (`State.stuck_since`), or the review run has a valid result. The head's
    steps go on with it. The job of a finished head is over when something else holds it now, when a check went red,
    rows of the heavy runs are open or a review found a defect, when another request for changes came or none it came
    for stands any more, or when the changes a person requested were ordered often enough (`REOFFERS`): then the
    reviewer's word is missing. After any other reason (`rounds`, `no_push`) the job comes again until there is a new
    head (`_rested`). A job no session got yet is withdrawn then (`_decide`)."""
    order = state.order
    if not facts.leads or order is None:
        return False
    if _before_reviews(order):
        # the hub reads what holds a head from its merge only once its checks are green: the fact itself decides here,
        # and while it is unknown the job stays
        return facts.unfit is False
    if order.reason in (*JOB_HOLDS, NOT_MERGED):
        read = facts.hold_read
        if order.reason == CHANGES_REQUESTED:
            stand = set(facts.requests or ())
            another = stand - {*order.requests, *state.changes}
            read = read and facts.requests is not None  # reviews nobody could read take no request back
            # a job without a request left lost it in an earlier pass (`_requested`), whatever this one could read
            back = not order.requests or (read and not stand & set(order.requests))
            if another or back or (order.delivered_at is not None and order.rested >= REOFFERS):
                return True
        now_held = read and facts.hold != (None if order.reason == NOT_MERGED else order.reason)
        if order.reason == CHANGES_REQUESTED and facts.hold == MERGE_RING:
            now_held = False  # named before the request, which stands all the same: one job after the other
        waits = order.reason == NOT_MERGED and facts.held  # the hub's own step waits for the person now
        defects = any(found is not None and found.result == DEFECTS for found in (facts.review1, facts.review2))
        return now_held or waits or defects or facts.ci in ("failure", ROWS_OPEN)
    if order.reason == CHECKS_REASON:
        # a job for light checks that have no run yet, or for held ones, is over as well once a check of the head runs
        runs = state.stuck_since is not None and facts.wait[0] == CHECKS_PENDING
        return runs or facts.ci in ("success", "failure", ROWS_OPEN)
    review = {1: facts.review1, 2: facts.review2}.get(order.run or 0)
    return order.reason == NO_VERDICT and review is not None and review.result != INVALID


def _rested(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State | None:
    """While the hub leads, the delivered fix, conflict or ask job of the head ordered again (module docstring, "A job
    nobody works on"): nobody works on it (`_idle`), or its delivery is older than `CHECKS_WAIT`, whatever still counts
    as work but an open turn of the session, which never comes here (`_decide`). None while somebody works on
    it, and for a job that is not the step's own (`_rests`)."""
    order = state.order
    if order is None or not _rests(facts, state):
        return None
    if now - _began(state) <= CHECKS_WAIT and not _idle(facts, state, order, now):
        return None
    return _offered(facts, state, replace(order, rested=order.rested + 1), now, make_id)


def _rests(facts: Facts, state: State) -> bool:
    """While the hub leads, the step waits for the result of its own delivered fix, conflict or ask job, so only
    `_rested` ends the wait. Not for a job of an earlier step, which the state still holds while auto-fix works on a
    conflict (`_repaired`)."""
    order = state.order
    return facts.leads and order is not None and rests_on(state.step, order.kind, order.delivered_at)


def rests_on(step: str, kind: str, delivered_at: datetime | None) -> bool:
    """Whether the job `kind` is the step's own delivered fix, conflict or ask job (`_rests`)."""
    return kind in REST_KINDS and delivered_at is not None and step == STEP_OF[kind]


def again_at(began: datetime, rested: int, ends: Iterable[datetime | None], held: datetime | None = None) -> datetime:
    """Until when a delivered job nobody works on is left alone, before it is ordered again (`_rested`): the growing
    bound of `_idle` after the newest of its delivery `began` and of `ends`, not before `held`, at the latest
    `CHECKS_WAIT` after the delivery."""
    bound: timedelta = min(REVIEW_IDLE * 2 ** min(rested, REST_DOUBLINGS), FIX_WAIT)
    idle = max(at for at in (began, *ends) if at is not None) + bound
    return min(idle if held is None else max(idle, held), began + CHECKS_WAIT)


def review_again_at(began: datetime, quiet: datetime | None, rested: int = 0) -> datetime:
    """Until when a delivered review job nobody works on is left alone, before it is ordered again (`_run_ended`):
    `REVIEW_IDLE` after the later of its delivery `began` and the newest end `quiet` of the task's work, at the latest
    `REVIEW_WAIT` after the delivery. The wait grows with every time a limit refused its subagent (`rested`)."""
    return min(max(began, quiet or began) + growing(rested), began + REVIEW_WAIT)


def _idle(facts: Facts, state: State, order: Order, now: datetime) -> bool:
    """Nobody works on the delivered job `order`: the session's turn ended, no subagent, operation or check run of the
    pull request runs, and the bound passed since the job's delivery and since the newest end of a turn or a check run.
    The bound is `REVIEW_IDLE`, doubled with every time the job was ordered again for that (`Order.rested`), at most
    `FIX_WAIT`. An operation that ended holds the job only for `DELIVERY_BOUND`, as long as `Facts.operated_at` names
    it, and does not start the growing bound again. Work the job itself began counts before its first push
    (`Facts.may_work`): a second job beside a running fix is worse than a late one. Work of another pull request does
    not count, and work the hub can tie to none (`Facts.untied`) holds the job no longer than the bound, which is at
    least `REVIEW_IDLE` and which no change of a subagent the hub ties to none starts again (`Facts.rested_since`,
    ADR-4700). Nobody works on a job lost with its session (`Facts.lost`), whatever else counts as work; until it counts
    as lost it is left to the session of today (`_left`), also one that only this bound orders again: an `ask` job, or
    one `_interrupted` offered often enough."""
    working = facts.operating or facts.helping or facts.helper_busy_since is not None
    if facts.checking or (((working and not facts.untied) or facts.may_work) and not facts.lost):
        return False
    if _left(facts):
        return False
    if not facts.turn_ended or not facts.helpers_read:
        return False
    ends = (facts.rested_since, facts.operated_at, facts.checked_at)
    return now > again_at(_began(state), order.rested, ends)


def _left(facts: Facts) -> bool:
    """The delivered job went to a main session another one took the place of, and it is left to that one (module
    docstring, "An interrupted job"): it has not begun (`Facts.starting`), or its first `REVIEW_IDLE` is not over
    (`Facts.lost_at`). A second job beside one it goes on with is worse than a late one, so nothing orders the job again
    meanwhile; the longest wait of the step still ends it."""
    return facts.starting or (facts.lost_at is not None and not facts.lost)


def asks_on(stored: dict[str, Any]) -> bool:
    """Whether the kept state `stored` (`State.json`) asks the person for a reason a conflict does not end (`no_push`,
    `rounds`): the machine then orders no conflict of its head, so auto-fix does (`store.leading`)."""
    reason = (stored.get("order") or {}).get("reason")
    return stored.get("step") == ASKED and reason not in _CONFLICT_ENDS


def conflict_ordered(stored: dict[str, Any]) -> bool:
    """Whether the conflict of the head of the kept state `stored` (`State.json`) was ordered already: auto-fix then
    leaves it alone, whatever the pull request's label or the machine's question say since (`store.leading`)."""
    return stored.get("conflict_given") is True or (stored.get("order") or {}).get("kind") == CONFLICT


def conflict_ordered_led(stored: dict[str, Any]) -> bool:
    """`conflict_ordered`, but only an order the machine gave while the hub led (`State.conflict_given`, `Order.leads`):
    it keeps auto-fix off for its head also once the setting of the workgroup is off (`store.leading`). A conflict job
    of a machine that never led - given after auto-fix's `AUTO_FIX_WAIT` - leaves auto-fix as before."""
    order = stored.get("order") or {}
    return stored.get("conflict_given") is True or (order.get("kind") == CONFLICT and order.get("leads") is True)


_BY_STEP = {
    REVIEW_1: REVIEW_RUNNING,
    REVIEW_2: REVIEW_RUNNING,
    FIXING: FIX_RUNNING,
    CONFLICT: FIX_RUNNING,
    RERUN: RERUN_PENDING,
    ASKED: SESSION_ASKED,
    CLOSING: READY_PENDING,
}
"""The reason of a step whose delivered job is what the machine waits for (`_named`)."""
_ANEW = frozenset({*NAMED, *_BY_STEP.values()})
"""The reasons every decision of a hub that leads names again, so one of an earlier decision never stays (`decide`)."""


def _named(facts: Facts, state: State, now: datetime) -> State:
    """While the hub leads, the state with the reason of its wait (module docstring, "The hub leads"): none while a job
    waits for its delivery (the job is the reason) unless stale facts hide it (`_hiding`), else the one the decision
    named, else the one of the step
    (`_reason`); without any since `SILENT_AFTER`, `SILENT`."""
    if state.waiting and state.hidden_since is None:
        return replace(_waiting(state, NO_WHY), silent_since=None)
    if state.wait_reason is not None:
        return replace(state, silent_since=None)
    reason = _reason(facts, state, now)
    if reason is not None:
        until = _turn_until(facts, state) if reason == TURN_OPEN else None
        return replace(_waiting(state, (reason, None, ()), until), silent_since=None)
    since = state.silent_since or now
    silent = (SILENT, None, ()) if now - since > SILENT_AFTER else NO_WHY
    return replace(_waiting(state, silent), silent_since=since)


def _turn_until(facts: Facts, state: State) -> datetime | None:
    """`State.wait_until` of the open turn of the author of a head without a Review 1 (`_finished_in_turn`); None for
    every other turn, which no time ends."""
    own = facts.leads and facts.review1 is None and state.step in (OBSERVE, QUICK) and not facts.unchanged
    return _own_turn_until(facts, state) if own else None


def _reason(facts: Facts, state: State, now: datetime) -> str | None:
    """The reason of a wait the decision named none for (`_named`); None when there is none, which is an error. The
    waits before a review for something the hub is to know are named where they are decided (`_awaiting`)."""
    if not facts.turn_ended:
        return TURN_OPEN
    if state.step == DONE:
        return _done_reason(facts)
    if state.step == OBSERVE and _without_change(facts, state, now):
        return NO_CHANGE_YET if facts.unchanged else CHANGE_UNREAD
    return _BY_STEP.get(state.step)


def _done_reason(facts: Facts) -> str:
    """Why a finished head waits (module docstring, "A finished pull request")."""
    if facts.held:
        return PERSON_WAIT
    if facts.hold in (EARLIER_OPEN, NO_CHANGE_YET):
        return facts.hold
    if facts.hold in PERSON_HOLDS or facts.hold == CHANGES_REQUESTED:  # asked for already (`_finished`)
        return PERSON_MERGE
    return READY_PENDING if facts.draft else MERGE_PENDING


def _lateness(facts: Facts, state: State, now: datetime) -> State:
    """While the hub leads, whether the head's review job or its light checks start late (module docstring, "A late
    start is an error"). The waits of `LATE_WAITS` count together from the first of them; a wait for auto-fix's order
    (`Facts.fix_open`) is work. The light checks count from the head's own clean Review 1, which is what starts them."""
    lacks = facts.review1 is None or facts.review2 is None
    if not state.waiting and lacks and state.wait_reason in LATE_WAITS and not facts.fix_open:
        since = state.late_since or now
        return replace(state, late_since=since, late=state.wait_reason if now - since > LATE_AFTER else None)
    first = facts.review1
    absent = facts.light_absent and facts.mergeable != "conflict"
    late = absent and first is not None and first.result == NO_DEFECT and now - first.at > LATE_AFTER
    return replace(state, late_since=None, late=LIGHT_MISSING if late else None)


def _unconfirmed(facts: Facts, state: State, now: datetime) -> State:
    """A job the device has not confirmed as delivered (module docstring, "An unconfirmed job"): within
    `DELIVERY_BOUND` nothing changes; after it, the job's result on the head counts as its delivery (at the job's own
    time, so its step's wait and the freshness of an invalid record count from there; the job is not overdue), else
    the job is `overdue` and told again (`retold`). A job that waits for the end of the session's turn (`Order.parked`)
    is offered to nobody yet, so it is not overdue, and its bound begins with that end (`Order.offered`); one parked
    while the hub led counts as every other once it does not, since no later decision ends that wait."""
    order = cast(Order, state.order)  # `waiting`: the state holds a job
    if now - order.at <= DELIVERY_BOUND:
        return state
    if _answered(facts, order):
        return replace(state, order=replace(order, delivered_at=order.at))
    return state if order.parked and facts.leads else replace(state, order=retold(order, now))


def growing(times: int) -> timedelta:
    """The wait after `times` repetitions: 15, 30, 60 and then every 120 minutes (`FIX_WAIT`), as `_idle` counts."""
    wait: timedelta = min(DELIVERY_BOUND * 2 ** min(times, REST_DOUBLINGS), FIX_WAIT)
    return wait


def retold(order: Order, now: datetime) -> Order:
    """The undelivered job as its device is told of it by `now` (module docstring, "An unconfirmed job"): `overdue`
    after the first wait of `growing`, one more `told` after each later one. Waits the hub missed count, so a hub that
    was down tells the device once and not once for each of them."""
    due, at = 0, (order.offered or order.at) + growing(0)
    while now > at:
        due, at = due + 1, at + growing(due + 1)
    return replace(order, overdue=order.overdue or due > 0, told=max(order.told, due - 1))


def start_wait(order: Order) -> timedelta:
    """How long the session the hub started for the job (`Order.woken`) must have ended before the next one starts:
    30, 60 and then every 120 minutes, so a task whose sessions keep ending costs no start every ten minutes. None for
    the first start."""
    return timedelta() if order.woken is None else growing(order.starts + 1)


REOFFER_KINDS = frozenset({REVIEW_1, REVIEW_2, FIX_REVIEW, FIX_CHECKS, RERUN, CONFLICT})
"""The jobs offered again after their session ended without their result (`_interrupted`): those whose result the hub
reads - a review comment of the run, or a new head - or that are harmless twice (a re-run GitHub refuses). Not a
closing, ask or write-back job: their comment or question may have reached GitHub or the person already."""


def _interrupted(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """An interrupted job (module docstring): the step's own job was delivered, the session it went to is gone
    (`Facts.gone`), or another one took its place without the job (`Facts.lost`), and the head carries no result of it,
    so the same job - kind, run and facts - is offered again as a new, undelivered job of the step, at most `REOFFERS`
    times; `store.wake` starts a main session for it at once where none runs. A conflict that is over needs none. One
    lost to the session of today that is no review job waits for a check run of the head that goes on
    (`Facts.checking`), at the latest `CHECKS_WAIT` after its delivery: that run may be the result of its new head, or
    for a `rerun` job the run it started again. The result of a review is no check, and where no session is left nobody
    else reads one. A `rerun` job whose retry has shown is not offered again (`_rerun_over`): the head's steps go on.
    Nor is one of whose runs none is proven red at its attempt: it waits (`_rerun_held`, `_rerun_left`). The offer is
    hidden until facts from after it prove that run red (`hidden`). Nor is a job for a red light check alone once every
    light check passed: the head's steps go on, with the job for its rows where these are open (`_checks_passed`).
    Its step's wait counts from its new delivery. The light checks a first `review_1` job named are not named again:
    they were dispatched on this head already (ADR-1478, `State.lit`). Test (c) of 2026-12-23: the recovery took 41
    minutes and the next session got `fix_checks` instead of the interrupted job."""
    order = state.order
    if order is None or order.delivered_at is None or order.kind not in REOFFER_KINDS:
        return state
    if state.step != STEP_OF[order.kind] or order.at != state.since or order.reoffered >= REOFFERS:
        return state  # not the step's own job any more, or offered often enough: the step's waits decide
    merges = facts.lost and order.kind == CONFLICT and facts.mergeable == CLEAN
    # its retry has shown, or nobody knows, or the fix of a review's findings brings a new head anyway
    unproven = order.kind == RERUN and (not _still_red(facts, order) or _defective(facts))
    over = _rows_over(facts, state) or _checks_passed(facts, order)
    if merges or unproven or over or _answered(facts, order):
        return state
    checked = order.kind not in (REVIEW_1, REVIEW_2)
    if facts.checking and not facts.gone and checked and now - _began(state) <= CHECKS_WAIT:
        return state  # its result may be on its way, as in `_idle`
    if facts.records and outdated(order):
        return _anew(state, now)
    return _offered(facts, state, replace(order, reoffered=order.reoffered + 1), now, make_id)


def _defective(facts: Facts) -> bool:
    """A review of the head found defects: their fix is a new head, so no retry of this one is offered again."""
    return any(review is not None and review.result == DEFECTS for review in (facts.review1, facts.review2))


def _checks_passed(facts: Facts, order: Order) -> bool:
    """The job `fix_checks` came for a red light check alone - neither for the rows of the heavy runs nor for the
    findings of a review as well - and every light check of the head passed since."""
    alone = order.kind == FIX_CHECKS and not (rows_job(order) or order.findings or order.comment_id is not None)
    return alone and facts.ci in ("success", ROWS_OPEN)


def _offered(facts: Facts, state: State, order: Order, now: datetime, make_id: MakeId) -> State:
    """The state with its delivered job `order` offered again as a new, undelivered one (`_interrupted`, `_rested`). A
    job `rerun` begins its wait for the proof with that offer (`_rerun_hidden`)."""
    again = repeated(_renewed(facts, order), now, make_id)
    offered = replace(_waiting(state, NO_WHY), order=again, since=now, held_run=None)
    return _hiding(facts, offered, now) if again.kind == RERUN and hidden(facts, offered) else offered


def repeated(order: Order, now: datetime, make_id: MakeId) -> Order:
    """The delivered job `order` as a new, undelivered one (`_offered`, `store.hand_backs`)."""
    return replace(
        order,
        id=make_id(),
        at=now,
        delivered_at=None,
        session_id=None,
        woken=None,
        overdue=False,
        parked=False,
        waited=False,  # the turn the job before waited for says nothing of the one this job reaches
        offered=None,
        unproven=False,
        held=None,
        mid=False,
        told=0,
        starts=0,
        able_since=None,
        able_seen=None,
        light=(),  # the light step reads only this; the base names a review's prompt and Review 2's model
    )


def handed_over(state: State, now: datetime, *, same: bool = False) -> State:
    """The state of a pull request another task drives from now on (`store._taken_from`, `store._closed`). What the
    machine knows of the head stays - its rounds, judgements and writes, and a delivered review, re-run or closing job,
    whose result comes to the head whoever got it -, so no review of the head is ordered twice. A job no session got yet
    is withdrawn, and a fix, conflict or ask job of the task before ends: its session no longer writes the head, so the
    facts of the head give the new task its own job. With `same` the hub leads the pull request again for the task it
    led it for before (`store.resumed`): every delivered job stays, since its session may still work on it, and so does
    what the head remembers of its conflict; only a job no session got yet is withdrawn."""
    state = replace(state, taken=state.taken if same else None, late_since=None, late=None)
    order = state.order
    if order is None or (order.delivered_at is not None and (same or order.kind not in REST_KINDS)):
        return state
    given = same and state.conflict_given and order.kind != CONFLICT
    if order.delivered_at is None:
        state = _withdrawn(state)
    return _anew(replace(state, conflict_given=given), now)


def outdated(order: Order) -> bool:
    """Whether `order` is a review job from before the review records decided, for the time they do: it asks for a
    review comment, or carries a scope of ADR-1476. A comment and not a record may have allowed it, so it is handed to
    no session (`agent_hub.notices.coordinator.listed`), and the next pass orders what the records ask for."""
    return order.kind in (REVIEW_1, REVIEW_2) and (not order.records or order.scope is not None)


def _anew(state: State, now: datetime) -> State:
    """The state without its `outdated` job: the head is observed again, so its steps start with Review 1."""
    return _waiting(replace(state, step=OBSERVE, order=None, since=now, tries=0), NO_WHY)


def _renewed(facts: Facts, order: Order) -> Order:
    """A job no session has yet, or one offered again, while the records decide: it names the earlier head the facts
    prove in this pass, and none while they prove none, which is the full review; a later pass that proves one again
    names it again (ADR-3099). A job for a merge that did not come names the merge request as this pass read it.
    A job `rerun` names only those of its runs that are still red at their attempt, and all of them while the hub reads
    none as red. What a delivered job says never changes."""
    if order.reason in (MERGE_STOPPED, NOT_MERGED) and facts.hold_read:
        return replace(order, code=facts.merge_code, merging=facts.merging)
    if order.kind == RERUN:
        red = tuple(run for run in order.runs if run in facts.rerun)
        return replace(order, runs=red or order.runs, unproven=order.unproven and not _proven(facts, order))
    if not facts.records or order.kind not in (REVIEW_1, REVIEW_2):
        return order
    named = facts.reviewed[cast(int, order.run) - 1]
    # the step of an earlier head names the base branch (`_review_facts`)
    return replace(order, reviewed=named, base=order.base if named is None else facts.base or None)


def _answered(facts: Facts, order: Order) -> bool:
    """The head carries the result of the job: a review comment of its run posted after the job (`review_1`,
    `review_2`). A fix job's result is a new head, which starts the head's steps anyway; the other jobs leave nothing
    the hub reads."""
    review = {REVIEW_1: facts.review1, REVIEW_2: facts.review2}.get(order.kind)
    return review is not None and review.at >= order.at


def _rerun_over(facts: Facts, order: Order) -> bool:
    """The job `rerun` has nothing left to ask for: the hub knows the checks of the head, and none of the runs the job
    names is red at the attempt it names any more - its newest run passed, or a later attempt failed, whose fix is the
    head's next step (`_red`) - or the head is red and no run of it is re-run any more, as another check is red beside
    them (`checks.triage`): its fix is due whichever attempt is red. Not while a check is pending, the facts are stale
    or the triage did not read (`Facts.rerun_unread`): then nobody knows the result. Where the triage names any run it
    names every red one, so a run missing there is red no more."""
    return order.kind == RERUN and _checks_known(facts) and not _still_red(facts, order)


def _checks_known(facts: Facts) -> bool:
    """The hub knows the result of the head's checks and, where they are red, which attempts are (`_rerun_over`)."""
    return _known(facts.ci, unread=facts.rerun_unread)


def _known(ci: str, *, unread: bool) -> bool:
    return ci in ("success", ROWS_OPEN) or (ci == "failure" and not unread)


def _still_red(facts: Facts, order: Order) -> bool:
    """A run the job `rerun` names is proven red at the attempt it names, so its one retry is still to come."""
    return bool(set(order.runs) & set(facts.rerun))


def _rerun_left(facts: Facts, state: State, now: datetime) -> datetime | None:
    """Until when the delivered job `rerun` of the head is left to the session of today (`_left`), or its next offer
    (`_interrupted`, `_rerun_again`) waits for a check run that goes on or for the proof that its runs are still red:
    `fix_checks` in its place would end the retry for good. In another step, where held checks or a review moved the
    head, that proof is waited for only while the triage of the red head did not read (`Facts.rerun_unread`). None once
    the retry has shown (`_rerun_over`), for every other job, and `CHECKS_WAIT` after the delivery. The head's wait for
    its checks (`State.checks_since`) is no bound here: it may have begun hours before the job."""
    order = state.order
    if order is None or order.kind != RERUN or _rerun_over(facts, order):
        return None
    latest = _rerun_began(facts, state) + CHECKS_WAIT
    own, red = state.step == RERUN, _still_red(facts, order)
    waits = facts.lost and facts.checking and (own or red)
    unproven = (facts.lost or facts.gone) and not red and (own or facts.rerun_unread)
    held = (waits or unproven) and order.reoffered < REOFFERS
    if now > latest or not (held or _left(facts)):
        return None
    return latest if held or facts.lost_at is None else min(facts.lost_at, latest)


def _rerun_held(facts: Facts, state: State, reviews: Mapping[int, Review | None], now: datetime) -> State | None:
    """The wait of a lost job `rerun`, or of one left to the session of today (`_rerun_left`), while nobody knows the
    checks of the head (`_checks_known`): in its own step, since a review or the step `checks` in its place would end
    the retry for good. None where a review found defects, whose fix is a new head whatever the retry says - a conflict
    (`_head`) and migrations that no longer fit (`_judged`) come before this wait for the same reason -, and where
    nothing makes the checks green by itself (`_stuck`), which keeps its shorter wait. While the hub leads it counts as
    the head's wait for its checks from the delivery of the job, or from where that wait began before it
    (`State.checks_since`), so `CHECKS_WAIT` does not start anew after it. A red head whose attempts are read waits in
    `_red`."""
    if state.step != RERUN or _checks_known(facts) or _stuck(facts):
        return None
    until = _rerun_left(facts, state, now)
    defects = any(review is not None and review.result == DEFECTS for review in reviews.values())
    if until is None or defects:
        return None
    if facts.leads:
        state = replace(state, checks_since=state.checks_since or _rerun_began(facts, state))
    return _waiting(state, (RERUN_PENDING, None, ()), until)


def _rerun_again(facts: Facts, state: State, now: datetime) -> Order | None:
    """The job `rerun` lost with its session (`Facts.gone`, `Facts.lost`) that a red head offers again in place of
    `fix_checks` (`_red`): held checks (`_stuck`) or a review moved the head on to another step, where `_interrupted` no
    longer offers it, and a run of it is proven red at the attempt it names, so that retry never ran. As there, it
    waits for a check run that goes on while another session is there, comes at most `REOFFERS` times, and not where a
    review found defects (`_defective`)."""
    order = state.order
    if order is None or order.kind != RERUN or order.delivered_at is None or order.reoffered >= REOFFERS:
        return None
    if not (facts.gone or facts.lost) or not _still_red(facts, order) or _defective(facts):
        return None
    waits = facts.checking and not facts.gone and now - order.delivered_at <= CHECKS_WAIT
    return None if waits else replace(order, reoffered=order.reoffered + 1)


def _head(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The steps of the head (module docstring, points 4 to 6, "Carry-over" and "A head without change")."""
    if state.step == OBSERVE and _without_change(facts, state, now):
        return _waiting(state, (NO_CHANGE_YET, None, ()) if facts.unchanged else NO_WHY)
    if state.wait_reason == NO_CHANGE_YET:
        state = _waiting(state, NO_WHY)  # the head's count named a change after all: the head's steps decide
    if facts.mergeable == "conflict":
        return _conflict(facts, state, now, make_id)
    if facts.leads and facts.mergeable == UNKNOWN and _conflict_stands(facts, state):
        # a merge state GitHub computes again ends no conflict: its job stays the head's, so it is never given twice
        return _unpushed(facts, state, now, make_id)
    state = _needless(facts, _settled(state, now))
    back = _given_back(facts, state, now, make_id)
    if back is not None:
        return back
    return _judged(facts, *_reviews_of(facts, state, now), now, make_id)


def _judged(facts: Facts, state: State, reviews: dict[int, Review | None], now: datetime, make_id: MakeId) -> State:
    """The steps of the head by the reviews it counts (`_reviews_of`): its migrations first (`_unfit`), then the wait
    of a lost job `rerun` (`_rerun_held`), then its checks, then its reviews. The job for the migrations takes the
    place of the review it names, so before Review 1 the pause of a pull request with many rounds holds it as well
    (`_paused`)."""
    unfit = _unfit(facts, state, reviews, now)
    if unfit is not None:
        paused = _paused(facts, state, unfit, now)
        if paused is not None:
            return _waiting(state, (ROUNDS_PAUSE, None, ()), paused)
        return _ask(state, now, make_id, MIGRATIONS, run=unfit)
    held = _rerun_held(facts, state, reviews, now)
    if held is not None:
        return held
    review1, review2 = reviews[1], reviews[2]
    # a check that is red on the base as well orders nothing, so Review 1 and the fix of its findings go on
    first = (review1 is None or review1.result != NO_DEFECT) and facts.ci == "failure"
    goes_on = first and (_on_red_base(facts, state, now) or _findings_worked(facts, state, review1, now))
    if _ends_wait(facts, review1) and not goes_on and (review2 is None or review2.result == INVALID):
        return _light_red(facts, state, now, make_id, review1)
    return _reviewed(facts, state, now, make_id, reviews)


def _findings_worked(facts: Facts, state: State, review1: Review | None, now: datetime) -> bool:
    """While the hub leads, somebody still works on the delivered job for the findings `review1` of the head (`_idle`),
    at most `CHECKS_WAIT` after its delivery: a red check gives no second job beside it, whatever became of the base
    meanwhile. Its new head runs the checks again; without one the job for both follows (`_light_red`)."""
    if not facts.leads or review1 is None or not _fixing(state, FIX_REVIEW, review1.comment_id):
        return False
    return now - _began(state) <= CHECKS_WAIT and not _idle(facts, state, cast(Order, state.order), now)


def _ends_wait(facts: Facts, review1: Review | None) -> bool:
    """The checks of the head end its wait for the reviews (module docstring, "Review 2 waits for the light checks"):
    a red light check once Review 1 has no defect, with the light checks on push (ADR-1478) or while the hub leads
    also before; missing rows of the heavy runs only after that Review 1, since no heavy run starts before it."""
    clean = review1 is not None and review1.result == NO_DEFECT
    if facts.ci == ROWS_OPEN:
        return clean
    return facts.ci == "failure" and (clean or bool(facts.light) or facts.leads)


def _light_open(facts: Facts, state: State, reviews: Mapping[int, Review | None]) -> bool:
    """Review 2 of the head has no job yet and waits for the light checks (module docstring, "Review 2 waits for the
    light checks"); so it does while nobody could read them (`Facts.light_unread`)."""
    if facts.ci != "pending" or state.step == REVIEW_2 or state.running == 2 or facts.wait[0] == FORK_HEAD:
        return False
    if facts.wait[0] == CHECKS_HELD:
        return facts.rows_open or facts.light_unread
    first = reviews[1]
    own = first is not None and first.carried_from is None
    # by review comments the label `ci` of the job `review_2` starts the checks of a draft that lacks it (ADR-902)
    return facts.records or facts.light_ran or not own or not facts.draft or facts.labelled


def _without_change(facts: Facts, state: State, now: datetime) -> bool:
    """A newly observed head gets no job (module docstring, "A head without change"): it adds nothing to its base, or
    the reader has not yet counted its changed files and `CARRY_WAIT` has not passed since the head was observed."""
    if facts.unchanged:
        return True
    return not facts.change_read and now - cast(datetime, state.since) <= CARRY_WAIT


def _reviewed(facts: Facts, state: State, now: datetime, make_id: MakeId, reviews: dict[int, Review | None]) -> State:
    """Review 1, then Review 2, then the checks of the head (module docstring, points 5 and 6); `reviews` the reviews
    the head counts (`_reviews_of`)."""
    for run in (1, 2):
        review = reviews[run]
        # a Review 2 of the head whose model the reader has not read yet: no job on unread data, for `FIX_WAIT`
        unread = run == 2 and facts.review2_unread and not _unread_long(state, now)
        awaited = _awaits_carry(facts, state, run, now) or _awaits_reviewed(facts, state, reviews, now)
        if review is None and (unread or awaited):
            return _awaiting(facts, state, run, now, reviews, unread=unread)
        if run == 2 and (review is None or review.result == INVALID) and _light_open(facts, state, reviews):
            return _checking(facts, state, now, make_id)
        if review is None or review.result == INVALID:
            return _review(facts, state, run, now, make_id, reviews=reviews)
        if review.result == DEFECTS:
            if _fixing(state, FIX_REVIEW, review.comment_id):
                return _unpushed(facts, state, now, make_id)
            records = facts.records  # the findings are those of the review record, not of a comment
            return _round(state, FIX_REVIEW, now, make_id, run=run, comment_id=review.comment_id, records=records)
    return _checks(facts, state, now, make_id, reviews)


def _awaiting(
    facts: Facts, state: State, run: int, now: datetime, reviews: dict[int, Review | None], *, unread: bool
) -> State:
    """The wait of review run `run` for something the hub itself is to know (`_reviewed`), with its end: the judgement
    of an earlier review (`_awaits_carry`, `_awaits_reviewed`), or the model of an unread Review 2 (`_unread_long`),
    after which the machine still waits for that run's own job (`_review`) or for what holds its first one
    (`_held_until`). Only a hub that leads names the reason, and only there an unread Review 2 has an end
    (`State.endless`)."""
    since, first = cast(datetime, state.since), reviews[1]
    ends = [since + CARRY_WAIT] if _awaits_carry(facts, state, run, now) else []
    if _awaits_reviewed(facts, state, reviews, now):
        ends.append((since if first is None else first.at) + CARRY_WAIT)
    reason = CARRY_PENDING if ends else REVIEW2_UNREAD
    if unread:
        ends.append((state.unread_since or now) + FIX_WAIT)
    if not (run == 2 and _light_open(facts, state, reviews)):  # else the wait for the light checks comes next
        ends.extend(_job_ends(facts, state, run, now))
    until = _expired(facts, state, first, max(ends) if facts.leads or not unread else None, now)
    why: Why = (reason, None, ()) if facts.leads else (state.wait_reason, state.wait_code, state.wait_read)
    return replace(_waiting(state, why, until), endless=until is None)


def _expired(
    facts: Facts, state: State, first: Review | None, until: datetime | None, now: datetime
) -> datetime | None:
    """The end `until` of a wait beside the Review 1 `first` (None: no time ends it), where that one is carried and
    started no light checks: after `LIGHT_WAIT` it counts no longer (`_reviews_of`), and a wait that lasts longer
    becomes the one for the head's own Review 1."""
    if first is None or first.carried_from is None or facts.light_ran:
        return until
    expires = first.at + LIGHT_WAIT
    if until is not None and until <= expires:
        return until
    return max([expires, *_job_ends(facts, state, 1, now)])


def _job_ends(facts: Facts, state: State, run: int, now: datetime) -> list[datetime]:
    """Until when `_review` waits for the result of the job of run `run` given already and, before the run's second
    start, for an unknown merge state (`_merge_until`), else for what holds its first one (`_held_until`)."""
    given = state.step == (REVIEW_1 if run == 1 else REVIEW_2)
    began = _began(state) if given else state.running_since if state.running == run else None
    if began is None:
        return _held_until(facts, state, run, now)
    until = _run_until(facts, run, began, _refusals(state))
    return [until, *(_merge_until(facts, state) if state.tries < REVIEW_TRIES else [])]


def _merge_until(facts: Facts, state: State) -> list[datetime]:
    """Until when an unknown merge state whose wait began already holds a review (`_merge_unknown`); empty where it
    holds none. A wait that begins later is a new one with its own reason and end."""
    if facts.mergeable != UNKNOWN or _merge_open(facts) or state.merge_since is None:
        return []
    if not _merge_conflicts(facts) and state.order is not None:
        return []
    return [state.merge_since + (FIX_WAIT if facts.fix_open else MERGE_WAIT)]


def _held_until(facts: Facts, state: State, run: int, now: datetime) -> list[datetime]:
    """Until when `_first_review` holds the first job of run `run`: for an unknown merge state (`_merge_until`), then
    for a review that runs already, for the author or for the pause after many rounds - but not where the conflict job
    takes the place of the review, or was given already."""
    if facts.mergeable == UNKNOWN and _conflict_stands(facts, state):
        return [_pushed_until(facts, state)]
    ends = _merge_until(facts, state)
    if facts.mergeable == UNKNOWN and not _merge_open(facts) and _merge_conflicts(facts):
        return ends
    since = cast(datetime, state.since)
    if _review_running(facts, state, run, now):
        ends.append(_held_from(facts, run, since) + REVIEW_WAIT)
    if run == 1 and _authored(facts, state, now):
        ends.append(since + AUTHOR_WAIT)
    paused = _paused(facts, state, run, now)
    return ends if paused is None else [*ends, paused]


def _unread_long(state: State, now: datetime) -> bool:
    """The hub's reader has not read the model of the head's Review 2 for `FIX_WAIT` (`State.unread_since`), also in a
    step whose own job is what the head waits for: the run is ordered as if there were none, so an unread row holds no
    pull request for ever (ADR-3398)."""
    return state.unread_since is not None and now - state.unread_since > FIX_WAIT


def _reviews_of(facts: Facts, state: State, now: datetime) -> tuple[State, dict[int, Review | None]]:
    """The reviews the head counts (`_carried`), and the state with `own_review1` once a carried Review 1 started no
    light checks within `LIGHT_WAIT` (module docstring, "Carry-over")."""
    first = _carried(facts, state, 1)
    if first is not None and first.carried_from is not None and not facts.light_ran:
        judged = cast(Carry, state.judged(1, facts.records))
        if now - judged.at > LIGHT_WAIT:  # the carried Review 1 started no light checks: the head gets its own
            state, first = replace(state, own_review1=True), None
    return state, {1: first, 2: _carried(facts, state, 2)}


def _light_red(facts: Facts, state: State, now: datetime, make_id: MakeId, review1: Review | None) -> State:
    """ADR-1478: a light check that went red on push ends the wait for the reviews of this head (`review1` the Review 1
    the head counts, `_carried`); Review 1 may still run in the session's subagent, which the hub cannot stop (the fix
    job tells the session to end it); the findings of a Review 1 with defects go into the same fix job, so one push
    fixes both."""
    defects = review1 is not None and review1.result == DEFECTS
    comment_id = cast(Review, review1).comment_id if defects else None
    # while the record decides the review row of Review 1 names no comment: the job names the record's findings
    findings = defects and facts.records
    open_run = 1 if review1 is None or review1.result == INVALID else 2
    left: tuple[int, datetime | None] | None = None  # the review whose subagent may still run, and its wait's start
    if state.step == (REVIEW_1 if open_run == 1 else REVIEW_2):
        left = (open_run, _began(state))
    elif state.running == open_run:
        left = (open_run, state.running_since)
    return _red(facts, state, now, make_id, review=open_run == 1, comment_id=comment_id, findings=findings, left=left)


def _carried(facts: Facts, state: State, run: int) -> Review | None:
    """The review of run `run` the head counts (module docstring, "Carry-over"): its own comment, else the hub's
    judgement `carried` of the run - for Review 1 only while the head needs no own Review 1, and never in a private
    repository, whose full suite and local CI report need review comments of the head (ADR-655) -, else None. Only a
    judgement of the source the switch `records_decide` names counts (`State.judged`)."""
    own = facts.review1 if run == 1 else facts.review2
    judged = state.judged(run, facts.records)
    if own is not None or judged is None or judged.outcome != CARRIED or facts.private or not facts.carry_on:
        return own
    if run == 1 and state.own_review1:
        return own
    return Review(NO_DEFECT, judged.comment_id, judged.at, carried_from=judged.head, record_id=judged.record_id)


def _awaits_carry(facts: Facts, state: State, run: int, now: datetime) -> bool:
    """A newly observed head waits for the hub's judgement of run `run` (module docstring, "Carry-over"): an older
    clean review could carry over and no judgement is there yet, the hub still compares it for a review that stays valid
    ("A review that stays valid"), or for Review 1 the hub can scope it and has not yet ("Scoped Review 1") - while
    `CARRY_WAIT` has not passed since the head was observed."""
    if state.step != OBSERVE or now - cast(datetime, state.since) > CARRY_WAIT:
        return False
    if run in facts.comparing:
        return True
    if run == 1 and facts.scopable and state.scope is None and not facts.records:  # else no scope (`_review_facts`)
        return True  # the hub's scope of a later Review 1 comes in the same pass (ADR-1476)
    return run in facts.carriable and state.judged(run, facts.records) is None


def _awaits_reviewed(facts: Facts, state: State, reviews: dict[int, Review | None], now: datetime) -> bool:
    """A run without a job waits for the facts that say whether an earlier clean head may be named (module docstring,
    "Reduced review of a conflict resolution"), at most `CARRY_WAIT` from the observation of the head, or from its
    Review 1 when that is there; not at all while the reader cannot get them (`Facts.unreadable`)."""
    if not (facts.records and facts.reviewed_unread) or facts.unreadable:
        return False
    first = reviews[1]
    if first is None:
        return state.step == OBSERVE and now - cast(datetime, state.since) <= CARRY_WAIT
    return state.step != REVIEW_2 and now - first.at <= CARRY_WAIT


def _conflict(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """GitHub reports a conflict for the head (module docstring, point 4): auto-fix (ADR-1088) has `AUTO_FIX_WAIT` from
    the step's start to bring a new head, then the session gets the conflict job, whose wait asks the person after
    `FIX_WAIT` (`NO_PUSH`) as without auto-fix; while auto-fix also works on it, that wait names `AUTO_FIX`. While the
    hub leads, the session gets the job at once, and again instead of the question (`_conflict_given`)."""
    if _fixing(state, CONFLICT):
        return _conflict_given(facts, state, now, make_id)
    # while the hub leads, at once: no wait for auto-fix, which leaves the pull request to the machine, but for an order
    # it gave before, nor for the list
    waiting = _repaired(facts, state, now, make_id) if facts.leads else _conflict_waits(facts, state, now)
    if waiting is not None:
        return waiting
    paths: dict[str, Any] = {} if facts.overlap is None else {"paths": facts.overlap[0], "overlap": facts.overlap[1]}
    return _round(state, CONFLICT, now, make_id, **paths)


def _repaired(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State | None:
    """While the hub leads, the wait for the order auto-fix gave for this conflict before (`Facts.fix_open`), at most
    `FIX_WAIT`, then the question to the person as after the machine's own conflict job; None without such an order."""
    if not facts.fix_open:
        return None
    if state.step != CONFLICT:
        state = _step(state, CONFLICT, now)
    if now - _began(state) <= FIX_WAIT:
        return _waiting(state, (AUTO_FIX, None, ()), _pushed_until(facts, state))
    late = _unpushed(facts, state, now, make_id)
    return replace(late, conflict_given=True) if late.step == ASKED else late


def _conflict_waits(facts: Facts, state: State, now: datetime) -> State | None:
    """The wait before the conflict job (`_conflict`): for auto-fix, then for the hub's list; None when it is over."""
    if facts.fixer:
        if state.step != CONFLICT:
            return _waiting(_step(state, CONFLICT, now), (AUTO_FIX, None, ()))
        if now - _began(state) <= AUTO_FIX_WAIT:
            return _waiting(state, (AUTO_FIX, None, ()))
    if facts.overlap_pending:  # ADR-1469: the hub's list of the files of both sides comes with the next build
        if state.step != CONFLICT:
            return _waiting(_step(state, CONFLICT, now), (CONFLICT_LIST, None, ()))
        if now - _began(state) <= PREPARE_WAIT:
            return _waiting(state, (CONFLICT_LIST, None, ()))
    return None


def _conflict_given(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The conflict job of the head was given: its wait asks the person after `FIX_WAIT` (`NO_PUSH`); while auto-fix
    also works on the conflict the wait names `AUTO_FIX` (Review 1 of #1944), bounded the same (test (a), gap 6). While
    the hub leads, auto-fix leaves the conflict to the machine, and the job comes again instead (`_rested`)."""
    if facts.fixer and not facts.leads and now - _began(state) <= FIX_WAIT:
        return _waiting(state, (AUTO_FIX, None, ()), _pushed_until(facts, state))
    return _unpushed(facts, state, now, make_id)


def _review(
    facts: Facts, state: State, run: int, now: datetime, make_id: MakeId, *, reviews: Mapping[int, Review | None]
) -> State:
    """Review run `run` has no valid result for the head (module docstring, point 5); `reviews` the reviews the head
    counts (`_carried`)."""
    kind, review = (REVIEW_1, facts.review1) if run == 1 else (REVIEW_2, facts.review2)
    if state.step != kind and state.running == run:
        # ADR-1478: a `rerun` or `fix_checks` job of a red light check left this run's subagent running: back to its
        # wait from where it began, not a second job (an invalid record posted meanwhile is a result of that wait)
        state = replace(
            state,
            step=kind,
            since=state.running_since,
            running=None,
            running_since=None,
            wait_reason=None,  # a new step: the reason of the wait before (`rerun_pending`) is gone
            wait_code=None,
            wait_read=(),
            wait_until=None,
            held_run=None,
        )
    if state.step != kind:
        return _first_review(facts, state, run, now, make_id, reviews=reviews)
    began = _began(state)
    fresh_invalid = review is not None and review.at >= began  # an invalid record from before the job is no result
    if not fresh_invalid and _waits_device(facts, run) and not facts.lost:
        return _waiting(state, (REVIEW_WAITS_DEVICE, None, ()))  # its `REVIEW_WAIT` begins with its first turn
    started, refusals = _run_from(facts, run, began), _refusals(state)
    # a limit refused the subagent, so no review ran: no try, and the job comes again after a growing wait
    refused = not fresh_invalid and facts.review_refused is not None and facts.review_refused >= began
    if not fresh_invalid and now - started <= REVIEW_WAIT and not _run_ended(facts, run, began, now, refusals):
        # the machine waits for the review's result, whose job is the reason: a re-run that has shown is no reason now
        why, until = NO_WHY, started + REVIEW_WAIT if started > began else None
        if refused and facts.leads and _none_runs(facts, run):  # also beside an operation that keeps the run open
            why, until = (REVIEW_REFUSED, None, ()), _run_until(facts, run, began, refusals)
        return _waiting(state, why, until)
    if state.tries >= REVIEW_TRIES and not refused:
        return _ask(state, now, make_id, NO_VERDICT, run=run)
    unknown = _merge_unknown(facts, state, now, make_id)  # point 4a, also before the run's second start
    if unknown is not None:
        return unknown
    tries, rested = (state.tries, refusals + 1) if refused else (state.tries + 1, 0)
    return _review_ordered(facts, state, run, now, make_id, reviews=reviews, tries=tries, rested=rested)


def _refusals(state: State) -> int:
    """How often in a row a limit refused the subagent of the step's review job (`Order.rested` of a review job)."""
    order = state.order
    return order.rested if order is not None and order.kind in (REVIEW_1, REVIEW_2) else 0


def _run_from(facts: Facts, run: int, began: datetime) -> datetime:
    """From when `REVIEW_WAIT` counts for run `run`: the step's start or delivery `began`, or the later time the review
    subagent that runs began to work (`_first_turn`), which may have waited for a device before."""
    return max(began, _first_turn(facts, run) or began)


def _first_turn(facts: Facts, run: int) -> datetime | None:
    """`Facts.review_began`, if that review can be review run `run` (`_newest_of_run`), else None: a Review 1 left over
    after its result, which got its device only then, moves no time of Review 2."""
    return facts.review_began if _newest_of_run(facts, run) else None


def _held_from(facts: Facts, run: int, since: datetime) -> datetime:
    """From when `REVIEW_WAIT` counts for the review that holds the first job of run `run` in the step begun at `since`
    (`_review_running`): while the hub leads, from that review's own start - its creation, or its first turn after a
    wait for a device -, whether that was before or after the step began. Else as for a delivered job (`_run_from`)."""
    if not facts.leads:
        return _run_from(facts, run, since)
    created = (_of_run(facts, run, facts.reviewing_since), _own_review(facts, run))
    if created == (None, None):
        return since
    return max(at for at in (*created, _first_turn(facts, run)) if at is not None)


def _run_ended(facts: Facts, run: int, began: datetime, now: datetime, refusals: int) -> bool:
    """The review run `run` of a delivered job ended without a result (module docstring, "A review that runs or ended"):
    the hub read the task's subagents, none that may be this run works (`_run_open`), and `REVIEW_IDLE` passed since the
    job's delivery and since the newest state change of the task's main session or of a subagent - a subagent whose turn
    ended without an answer (the GitHub quota), or none started at all (a failed start). The session's turn has ended
    too: the machine decides only then (`decide`). An operation of the task that has not ended keeps the run open
    (`Facts.operating`): the platform wakes the session when it ends, and `REVIEW_WAIT` still bounds the wait. The run
    of a job lost with its session has ended (`Facts.lost`), also once `_interrupted` offered it often enough, but not
    before it counts as lost: until then the session of today may start that review (`_left`)."""
    if facts.lost or _left(facts):
        return facts.lost
    return not _run_open(facts, run) and now > review_again_at(began, facts.helper_quiet_since, refusals)


def _run_open(facts: Facts, run: int) -> bool:
    """Work that may be the review run `run` goes on, or the hub did not read whether it does (`_run_ended`): a review
    subagent, or an operation of the task (`Facts.operating`)."""
    return facts.operating or not _none_runs(facts, run)


def _none_runs(facts: Facts, run: int) -> bool:
    """The hub read the task's subagents, and none that may be review run `run` runs. While the hub leads, a Review 1
    that runs on after its result is no Review 2 (`_of_run`)."""
    busy = _of_run(facts, run, facts.helper_busy_since) if facts.leads else facts.helper_busy_since
    return facts.helpers_read and busy is None


def _run_until(facts: Facts, run: int, began: datetime, refusals: int) -> datetime:
    """Until when `_review` waits for run `run` of a job delivered at `began` while the facts stay as they are: no
    longer than its begin where the job is lost with its session, and until it counts as lost before that, which has
    no time yet while the session of today still starts (`_run_ended`)."""
    if facts.lost:
        return began
    latest = _run_from(facts, run, began) + REVIEW_WAIT
    if facts.lost_at is not None:
        return min(facts.lost_at, latest)
    if facts.starting or _run_open(facts, run):
        return latest
    return review_again_at(began, facts.helper_quiet_since, refusals)


def _review_running(facts: Facts, state: State, run: int, now: datetime) -> bool:
    """A review of the head may run already (module docstring, "A review that runs or ended"): a subagent of the task
    created since the step began still runs, within `REVIEW_WAIT` of the step's start, or, while the hub leads, of the
    review's own start (`_held_from`) - so the first job of a run does not start the run a second time (test (a) of
    2026-12-23: the hub's `review_2` job came while the review it ordered ran on another order). While the hub leads
    only a review it ties to this pull request holds the job (`Facts.reviewing_since`), or one the session started
    itself since the push of the head, also before the hub saw the head (`_own_review`); neither is a Review 2 when it
    is older than the result of Review 1 (`_of_run`). One that waits for a device holds it without that bound
    (`_waits_device`). One the session started itself is tied to no head by a job, so while it waits the facts name
    it for `REVIEW_WAIT` after its creation at most (`store.Subagent.unread_until`)."""
    busy = _of_run(facts, run, facts.reviewing_since) if facts.leads else facts.helper_busy_since
    since = cast(datetime, state.since)
    runs = (busy is not None and busy >= since) or _own_review(facts, run) is not None
    if not (facts.helpers_read and runs):
        return False
    return _waits_device(facts, run) or now - _held_from(facts, run, since) <= REVIEW_WAIT


def _first_review(
    facts: Facts, state: State, run: int, now: datetime, make_id: MakeId, *, reviews: Mapping[int, Review | None]
) -> State:
    """The first job of review run `run` for the head (`_review`), unless the hub holds no merge state to order it on
    (point 4a), a review of the head may run already (`_review_running`), its author still writes (`_authored`) or the
    pull request had many rounds (`_paused`)."""
    unknown = _merge_unknown(facts, state, now, make_id)
    if unknown is not None:
        return unknown
    if _review_running(facts, state, run, now):
        waits = _waits_device(facts, run)
        reason = REVIEW_WAITS_DEVICE if waits else REVIEW_RUNNING
        started = _held_from(facts, run, cast(datetime, state.since))
        late = started + REVIEW_WAIT if started != state.since and not waits else None
        return replace(_waiting(state, (reason, None, ()), late), held_run=run)
    if run == 1 and _authored(facts, state, now):
        return _waiting(state, (WORK_RUNNING, None, ()), cast(datetime, state.since) + AUTHOR_WAIT)
    paused = _paused(facts, state, run, now)
    if paused is not None:
        return _waiting(state, (ROUNDS_PAUSE, None, ()), paused)
    tries = _first_tries(facts, state, run)
    return _review_ordered(facts, state, run, now, make_id, reviews=reviews, tries=tries)


def _first_tries(facts: Facts, state: State, run: int) -> int:
    """The count of the start a first job of review run `run` is: 1, and more after a withdrawn later start of the same
    run (`_undelivered`), whose own review of the session ended without a result. A result of Review 1 since then ends
    the count of Review 1, so Review 2 starts with 1."""
    first = facts.review1
    ended = run == 2 and first is not None and first.at >= cast(datetime, state.since)
    return 1 if state.step != OBSERVE or ended else state.tries + 1


def _review_ordered(
    facts: Facts,
    state: State,
    run: int,
    now: datetime,
    make_id: MakeId,
    *,
    reviews: Mapping[int, Review | None],
    tries: int,
    rested: int = 0,
) -> State:
    """The job of review run `run`, its `tries`-th start on the head, after a limit refused it `rested` times in a row
    (`_refusals`)."""
    kind = REVIEW_1 if run == 1 else REVIEW_2
    named = {**_review_facts(facts, state, run, reviews), "rested": rested}
    if run == 1 and facts.light and not state.lit:
        # ADR-1478: the first Review 1 job of the head names the dispatch of its light checks, so they run in
        # parallel with the review; every later job of the head names none (the checks ran on this head)
        named = {**named, "light": facts.light, "branch": facts.branch, "base": facts.base}
        return replace(_order(state, now, make_id, kind, tries=tries, **named), lit=True)
    return _labelled(facts, _order(state, now, make_id, kind, tries=tries, **named), now, make_id)


def _authored(facts: Facts, state: State, now: datetime) -> bool:
    """While the hub leads, a subagent that wrote the head still works on it (`Facts.writing`), so the head is not
    finished (module docstring, "The hub leads"), at most `AUTHOR_WAIT` after the step began."""
    if not facts.leads or not facts.writing:
        return False
    return now - cast(datetime, state.since) <= AUTHOR_WAIT


def _paused(facts: Facts, state: State, run: int, now: datetime) -> datetime | None:
    """While the hub leads, until when the first Review 1 of a head, or the job for its migrations before that review
    (`_judged`), waits after `ROUNDS` rounds of its pull request (module docstring, "Rounds that do not end"): 15, 30,
    60 and then every 120 minutes (`growing`) after the head came (`State.arrived`), whatever job of it was withdrawn
    since. The review of a new head starts the next cycle, so this one wait slows all its jobs. None before that many
    rounds, for Review 2 (`run`) and once the time passed."""
    if not facts.leads or run != 1 or state.total < ROUNDS:
        return None
    until = (state.arrived or cast(datetime, state.since)) + growing(state.total - ROUNDS)
    return until if now <= until else None


def _merge_open(facts: Facts) -> bool:
    """What the hub holds lets it order a review now (point 4a): GitHub's merge state is `clean`, or it is not current
    and either its last answer for exactly this head was, or there is none and the reader cannot get one now. A push to
    the base alone makes no finished head wait: a conflict it brings is known later and takes the review's place."""
    if facts.mergeable != UNKNOWN:
        return facts.mergeable == CLEAN
    if facts.fix_open:
        return False  # auto-fix is working on a conflict of the head
    return facts.merge_last == CLEAN or (facts.merge_last is None and facts.unreadable)


def _merge_conflicts(facts: Facts) -> bool:
    """Where no review may be ordered on the unknown merge state (`_merge_open`): the conflict job follows its wait,
    since auto-fix works on a conflict or the last answer, not `clean`, was one."""
    return facts.fix_open or facts.merge_last is not None


def _conflict_stands(facts: Facts, state: State) -> bool:
    """The conflict job of the head was given and nothing the hub holds says that the conflict is over: a last answer
    `clean` for exactly this head, given after it while the session's turn ran, ends the job's wait (`FIX_WAIT`)."""
    return _fixing(state, CONFLICT) and (facts.fix_open or facts.merge_last != CLEAN)


def _merge_unknown(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State | None:
    """Point 4a: the state while the hub holds no merge state of the head to order a review on; None: the review is
    ordered. The machine waits with the reason `merge_unknown` for at most `MERGE_WAIT` from the start of that wait
    (`State.merge_since`). Then, where GitHub's last answer for the head was a conflict or an order of auto-fix stands
    (`Facts.fix_open`, whose wait is its `FIX_WAIT`), the session merges the base (the job `conflict` with the reason
    `merge_unknown`, ADR-1469), and a merge that brings no new head asks the person after `FIX_WAIT` (`no_push`); while
    the hub leads the job is ordered again instead (`_rested`, ADR-3364). Without any answer the review is ordered: a
    head that got a job already waited for one before."""
    if facts.mergeable == CLEAN:
        return None
    if _conflict_stands(facts, state):
        return _unpushed(facts, state, now, make_id)  # the base merge of the head was given already
    if _merge_open(facts):
        return None
    conflicts = _merge_conflicts(facts)
    if not conflicts and state.order is not None:
        return None
    since = state.merge_since or now
    until = since + (FIX_WAIT if facts.fix_open else MERGE_WAIT)
    if now <= until:
        return replace(_waiting(state, (MERGE_UNKNOWN, None, ()), until), merge_since=since)
    return _round(state, CONFLICT, now, make_id, reason=MERGE_UNKNOWN) if conflicts else None


def _merge_known(state: State) -> State:
    """GitHub's merge state of the head is known (`clean` or `conflict`): the wait `merge_unknown` ended, so its start
    and its reason are cleared at once, whatever the machine decides now - also while the session's turn runs, while
    the head awaits a carry-over judgement or a scope, or while a Review 2 is unread (Review 2 of #2159). A later
    `unknown` starts a new wait of its own `MERGE_WAIT`."""
    if state.merge_since is None and state.wait_reason != MERGE_UNKNOWN:
        return state
    cleared = replace(state, merge_since=None)
    return _waiting(cleared, NO_WHY) if state.wait_reason == MERGE_UNKNOWN else cleared


def _labelled(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """A `review_2` job whose draft lacks the label `ci` (`Order.labels`, ADR-902): while the hub writes for the
    organization (`Facts.hub_writes`), the label is the hub's own write of the head, recorded once (`LABEL_CI`), and the
    job names no labels but that the hub sets it (`Order.hub`); else the job is unchanged."""
    order = cast(Order, state.order)
    if order.kind != REVIEW_2 or order.labels is None or not facts.hub_writes:
        return state
    earlier = state.write_of(LABEL_CI)
    if earlier is not None and not earlier.open:
        # the hub's one label write of the head ended - not written, or written and removed since (the draft lacks
        # `ci` again): the session sets it, as without the hub's writer (Review 1 of #1950)
        return state
    state = replace(state, order=replace(order, labels=None, hub=True))
    return _recorded(state, LABEL_CI, now, make_id)


def _needless(facts: Facts, state: State) -> State:
    """A label write the hub could not make is no job when the pull request carries `ci` already or is no draft any
    more: it is marked given back without one (Review 1 of #1950)."""
    if facts.draft and not facts.labelled:
        return state
    if not any(write.kind == LABEL_CI and _back_wanted(write) for write in state.writes):
        return state
    writes = tuple(
        replace(write, back=True) if write.kind == LABEL_CI and _back_wanted(write) else write for write in state.writes
    )
    return replace(state, writes=writes)


def _given_back(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State | None:
    """A label or closing comment of the head the hub could not write (`Write.failed`) goes back to the session once,
    as the job `write_back` (module docstring); the step and its wait stay as they are. None when there is none, and
    for a label or review comment while the record decides (`Facts.records`)."""
    if state.step in HELD_STEPS:
        # a fix, conflict, re-run or ask job of the head is never replaced: `_fixing` and the waits read it, so the
        # write waits until the step ends - a fix's new head drops it and records its own (Review 2 of #1950)
        return None
    # while the record decides, a label or review comment the hub could not write before is no job: the label starts
    # nothing and the review is the subagent's record (`Facts.records`)
    ended = (LABEL_CI, REVIEW_COMMENT) if facts.records else ()
    found = next((write for write in state.writes if _back_wanted(write) and write.kind not in ended), None)
    if found is None:
        return None
    labels = (*facts.labels, "ci") if found.kind == LABEL_CI else None
    order = Order(
        id=make_id(),
        kind=WRITE_BACK,
        head=cast(str, state.head),
        at=now,
        reason=found.kind,
        outcome=found.outcome,
        comments=found.comments,
        carried=found.carried,
        carried_records=found.carried_records,  # a carried record stays named, with the merge by a person
        labels=labels,
        run=found.run,
        write=found if found.kind == REVIEW_COMMENT else None,
        base=facts.base if found.kind == REVIEW_COMMENT else None,  # Review 2's record names the base's prompt
    )
    writes = tuple(replace(write, back=True) if write.id == found.id else write for write in state.writes)
    # the step's wait keeps its start: the delivery of the job the new one replaces (`_began`, Review 1 of #1950); a job
    # is the reason now, so a silent wait's reason of the step is cleared, as `_order` clears it; a job for the rows of
    # the heavy runs a session got stays remembered too, so its return counts no second round
    return replace(
        state,
        order=order,
        rows_got=_had_rows(state),
        writes=writes,
        since=_began(state),
        wait_reason=None,
        wait_code=None,
        wait_read=(),
        wait_until=None,
        held_run=None,
    )


def _settled(state: State, now: datetime) -> State:
    """A write claimed more than `CLAIM_WAIT` ago without its recorded outcome - the hub stopped after the call, or
    the transaction that records it failed - is ended `NO_OUTCOME`: it may have reached GitHub, so it is never written
    again, and `_given_back` treats it as every other unclear write (Review 1 of #1950)."""
    if not any(_unsettled(write, now) for write in state.writes):
        return state
    writes = tuple(replace(write, outcome=NO_OUTCOME) if _unsettled(write, now) else write for write in state.writes)
    return replace(state, writes=writes)


def _unsettled(write: Write, now: datetime) -> bool:
    return write.claimed_at is not None and write.outcome is None and now - write.claimed_at > CLAIM_WAIT


def _back_wanted(write: Write) -> bool:
    """The write goes back to the session (`_given_back`): one that ended without being written (`Write.failed`) and was
    not given back yet, whatever its kind (Review 2 of #1950: a refused review comment would otherwise hold the run for
    `REVIEW_WAIT`). The label `ci` goes back also with an `unclear:` outcome, since an added label is the same however
    often it is added. Any other write with such an outcome may have reached GitHub, so it is never given back: the
    session would post it twice (Review 1 of #1950)."""
    if not write.failed or write.back:
        return False
    return write.kind == LABEL_CI or not str(write.outcome).startswith("unclear:")


def _recorded(state: State, kind: str, now: datetime, make_id: MakeId, **params: Any) -> State:
    """The hub's write `kind` of the head, recorded once per head and kind (module docstring, "The hub's own
    writes")."""
    if state.write_of(kind, params.get("run")) is not None:
        return state
    found = Write(id=make_id(), kind=kind, head=cast(str, state.head), at=now, **params)
    return replace(state, writes=(*state.writes, found))


def _review_facts(facts: Facts, state: State, run: int, reviews: Mapping[int, Review | None]) -> dict[str, Any]:
    """What the job of a review run names. Review 1: the hub's scope of a later head while the switch is on and the
    scope is `scoped` (module docstring, "Scoped Review 1"). Review 2: Review 1's comment (and the older head it was
    carried over from), the labels with `ci` while a draft lacks it (ADR-902), whether the head needs the local CI
    report of a private repository (ADR-655) and the base branch, by which the job names the model Review 2 must run
    with (`texts.review2_model`, ADR-1882; without it the job named no model, second live test of 2026-12-21). After a
    carried Review 1 no label is named: before a Review 1 comment of the head only a person adds `ci` (ADR-983), and
    its light checks come from the head's own Review 1 after `LIGHT_WAIT` (module docstring). While the record decides
    (`Facts.records`) every review job asks for the record and none names the label, which starts nothing then, and
    names the last head with a clean record of its run (`Facts.reviewed`, ADR-3099). No Review 1 carries a scope then:
    where that head is named, the job's own prompt is the full review every head gets that is no mere merge of the base;
    where it is not, a condition of the reduced review is not proved, and the interdiff would leave out what no review
    read."""
    reviewed = facts.reviewed[run - 1] if facts.records else None
    if run == 1:
        scope = state.scoped(facts.records)  # a scope of the other source is none: the whole diff
        scoped = facts.scope_on and scope is not None and scope.outcome == SCOPED and not facts.records
        # the step of an earlier head names the base branch
        named = {} if reviewed is None else {"reviewed": reviewed, "base": facts.base or None}
        return {"run": 1, "scope": scope if scoped else None, "records": facts.records, **named}
    review1 = cast(Review, reviews[1])  # run 2 is ordered only after a clean Review 1
    wanted = facts.draft and not facts.labelled and review1.carried_from is None and not facts.records
    labels = (*facts.labels, "ci") if wanted else None
    return {
        "records": facts.records,
        "reviewed": reviewed,
        "run": 2,
        "comments": (review1.comment_id,),
        "labels": labels,
        "report": facts.private,
        "carried": (review1.carried_from, None),
        "carried_records": (review1.record_id, None),
        "base": facts.base or None,
        "review2": facts.review2_model,
    }


def _checks(facts: Facts, state: State, now: datetime, make_id: MakeId, reviews: Mapping[int, Review | None]) -> State:
    """Both reviews of the head are clean (module docstring, point 6)."""
    if facts.ci == "success":
        # while the hub leads and the records decide, no job: the hub keeps the closing record itself (`closed_carried`)
        if state.closed_head or (facts.leads and facts.records_decide):
            left = state.ready_open or not state.closed_head
            state = state if state.step == DONE else _step(state, DONE, now)
            state = _finished(facts, replace(state, closed_head=True, ready_open=left), now, make_id)
            if not _ready_left(facts, state):
                return state
            state = replace(state, ready_open=False)
        review1, review2 = cast(Review, reviews[1]), cast(Review, reviews[2])
        named: dict[str, Any] = {
            "comments": (review1.comment_id, review2.comment_id),
            "carried": (review1.carried_from, review2.carried_from),
            # the review record each carried review names while `records_decide` is on (texts name it, not a comment)
            "carried_records": (review1.record_id, review2.record_id),
        }
        if facts.records_decide:  # the hub's closing record alone counts: no comment (`Facts.records_decide`)
            closing = _order(state, now, make_id, CLOSING, recorded=True, **named)
            return replace(closing, closed_head=True)
        # the hub posts the closing comment itself (module docstring, "The hub's own writes"); one it recorded for this
        # head before stays its own also while it cannot write, or the session would post a second one: a write it
        # cannot make goes back to the session by itself (`_given_back`)
        written = state.write_of(CLOSING_COMMENT)
        hub = facts.hub_writes or (written is not None and written.outcome != STALE_WRITE)
        closing = _order(state, now, make_id, CLOSING, hub=hub, **named)
        if hub:
            closing = _recorded(closing, CLOSING_COMMENT, now, make_id, **named)
        return replace(closing, closed_head=True)
    if facts.ci in ("failure", ROWS_OPEN):
        return _red(facts, state, now, make_id)
    if state.step == DONE and state.stale_since is not None:  # beside the job `NOT_MERGED` it moves `hub_since` alone
        return _stale(facts, state, state.stale_since + CHECKS_WAIT, now, make_id)
    return _checking(facts, state, now, make_id)


def _ready_left(facts: Facts, state: State) -> bool:
    """The Ready of the closed draft is the session's (ADR-1905), so the job `closing` still comes: the hub's own Ready
    is held by what does not hold the session's (`Facts.session_ready`), or the hub leads no more. Ready stays apart
    from the merge, which keeps every condition of its own."""
    if not (state.step == DONE and state.ready_open and facts.draft) or facts.held:
        return False
    return facts.session_ready or not facts.leads


def _stale(facts: Facts, state: State, until: datetime, now: datetime, make_id: MakeId) -> State:
    """The finished head whose facts are only stale (module docstring, "A finished pull request"): it stays `done` with
    their read reason, not in `checks` and back, until `until`; then the job `ask`."""
    return _ask(state, now, make_id, CHECKS_REASON) if now > until else _waiting(state, facts.wait, until)


def closed_carried(facts: Facts, state: State) -> tuple[str | None, str | None] | None:
    """The older heads the reviews of the head were carried over from, for the closing record the hub keeps without a
    job (`_checks`, `store._closing_records`); None where a job `closing` closes the head."""
    if not (facts.leads and facts.records_decide and state.closed_head):
        return None
    first, second = (_carried(facts, state, run) for run in (1, 2))
    return (None if first is None else first.carried_from, None if second is None else second.carried_from)


def _checking(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The wait for the checks of the head, at most `CHECKS_WAIT`; none of that limit on a fork's head of
    which at least one required light workflow still has no run (module docstring, "A branch in a fork"). A delivered
    job `fix_checks` of the head stays its job meanwhile, so the same red check gives no second one; after that
    limit its own wait goes on (`_unpushed`). While the hub leads, that wait would offer the job for the rows again at a
    head whose light checks are not green (`_rows_over`), so the head waits for its checks instead, and
    the limit counts once per head (`_checks_end`): a head that comes back to this step after it asks at once. A lost
    job `rerun` waits for the checks in its own step before this one (`_rerun_held`)."""
    if state.step == FIXING and state.order is not None and state.order.kind == FIX_CHECKS:
        if now - _began(state) <= CHECKS_WAIT:
            return _waiting(state, facts.wait, _checked_until(facts, state, now))
        if not (facts.leads and _rows_over(facts, state)):
            return _unpushed(facts, state, now, make_id)
    until = _base_until(facts, state)
    if until is not None and now <= until:
        return _waiting(state, (BASE_RED, None, ()), until)  # a push to the base alone: its next facts decide
    state = _checks_begin(state, now, until)
    entered = state.step != CHECKS
    if entered:
        state = _step(state, CHECKS, now)
    if facts.wait[0] == FORK_HEAD:
        state = replace(state, fork_wait=True, checks_since=None)
    elif state.fork_wait and facts.wait[0] in (CHECKS_PENDING, CHECKS_HELD, LIGHT_MISSING):
        # a run appeared: the wait for the checks starts now
        state = _counted(facts, replace(state, fork_wait=False, since=now, checks_since=None), now)
    elif not state.fork_wait:
        state = _counted(facts, state, now)
        if facts.leads and (now > _checks_end(facts, state) or (facts.light_lost and _stuck(facts))):
            asked = _ask(state, now, make_id, CHECKS_REASON)
            return replace(asked, checks_since=None, stuck_since=state.stuck_since if _stuck(facts) else None)
        if not (entered or facts.leads):
            state = _waited(state, now, CHECKS_WAIT, CHECKS_REASON, make_id)
    if state.step != CHECKS:
        return state
    ends = _fork_ends(facts, state)
    why: Why = facts.wait if ends is None or now <= ends else (PERSON_MERGE, None, ())
    return _waiting(state, why, _checked_until(facts, state, now))


def _base_until(facts: Facts, state: State) -> datetime | None:
    """The end of the head's wait for its red base (`_on_red_base`) while the hub's facts of its checks are stale: they
    say neither that the base is red still nor that it is not. None in every other case."""
    if state.step != CHECKS or state.base_since is None or not (facts.leads and facts.checks_stale):
        return None
    return _base_end(state, state.base_since)


def _checks_begin(state: State, now: datetime, until: datetime | None) -> State:
    """The state whose wait for its red base or for its turn in the queue of the heavy runs is over: neither was one
    for its checks, so that wait begins after it; `until` the end of the wait for a base nobody could read
    (`_base_until`), which stays the head's one."""
    if until is not None:
        state = replace(_base_over(state, now), since=max(cast(datetime, state.since), until))
    elif state.step == CHECKS and state.base_since is not None:
        state = replace(_base_over(state, now), since=now)  # the checks run again
    return state if state.queue_place is None else replace(state, since=now, queue_place=None)


def _fork_ends(facts: Facts, state: State) -> datetime | None:
    """Until when a hub that leads waits in `checks` for the first run of a fork's light checks before it names the
    person who has to go on (module docstring, "A branch in a fork"); None for every other wait."""
    if not facts.leads or state.step != CHECKS or facts.wait[0] != FORK_HEAD:
        return None
    return _began(state) + LIGHT_WAIT


def _stuck(facts: Facts) -> bool:
    """Nothing makes the pending checks of the head green by itself: they are held, or the hub knows that no run of its
    light checks exists although one is owed (`Facts.light_absent`). Never while the facts or the light checks
    (`Facts.light_unread`) cannot be read, nor for a fork's head, whose reasons are others."""
    held = facts.wait[0] == CHECKS_HELD and not facts.light_unread
    return held or (facts.wait[0] == LIGHT_MISSING and facts.light_absent)


def _unstuck(facts: Facts, state: State) -> State:
    """While the hub leads, the state without the start of a wait for the checks that is over, in whatever step it is:
    every light check of the head passed (`State.checks_since`), or a check of it runs or ended (`State.stuck_since`),
    which the job `ask` still needs (`_cause_over`)."""
    if facts.leads and facts.ci in ("success", ROWS_OPEN):
        state = replace(state, checks_since=None)
    if state.step != ASKED and (facts.ci != "pending" or facts.wait[0] == CHECKS_PENDING):
        state = replace(state, stuck_since=None)
    return state


def _counted(facts: Facts, state: State, now: datetime) -> State:
    """While the hub leads, the step `checks` with the starts its ends count from (`_checks_end`)."""
    if not facts.leads:
        return state
    stuck = None if facts.wait[0] == CHECKS_PENDING else state.stuck_since
    if _stuck(facts):
        stuck = stuck or now
    return replace(state, checks_since=state.checks_since or state.since, stuck_since=stuck)


def _checks_end(facts: Facts, state: State) -> datetime:
    """When the step `checks` asks: `CHECKS_WAIT` after the head began to wait for its checks (`State.checks_since`)
    and, where nothing makes them green by itself (`_stuck`), `LIGHT_WAIT` after that began and after the hub's newest
    start of missing light checks, if that is earlier. Without a hub that leads, and beside a job of the head,
    `CHECKS_WAIT` after the step's wait began."""
    if not facts.leads or state.step != CHECKS:
        return _began(state) + CHECKS_WAIT
    limit = (state.checks_since or _began(state)) + CHECKS_WAIT
    if state.stuck_since is None or not _stuck(facts):
        return limit
    tried = facts.light_tried if facts.wait[0] == LIGHT_MISSING else None
    return min(limit, max(state.stuck_since, tried or state.stuck_since) + LIGHT_WAIT)


def _checked_until(facts: Facts, state: State, now: datetime) -> datetime | None:
    """`State.wait_until` of the wait for the checks (`_checking`): for one the reader could not read, whose reason
    alone names no end, for a fork's head until the person is named (`_fork_ends`), and where the wait ends earlier than
    `CHECKS_WAIT` after the step began (`_checks_end`, or a carried Review 1, `_expired`). Any other wait of a fork's
    head has none."""
    if state.fork_wait or facts.wait[0] == FORK_HEAD:
        ends = _fork_ends(facts, state)
        limit = usual = ends if ends is not None and now <= ends else None
    else:
        limit, usual = _checks_end(facts, state), _began(state) + CHECKS_WAIT
    until = _expired(facts, state, _carried(facts, state, 1), limit, now)
    told = facts.wait[0] in (None, CHECKS_PENDING, CHECKS_HELD, LIGHT_MISSING)
    return None if told and until == usual else until


def _finished(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The step `done` while the hub leads (module docstring, "A finished pull request"): the job for what a session can
    remove, the wait for a person or an earlier pull request, or the hub's own next step within `HUB_WAIT`. A merge
    request holds that hour as a check run does: while it goes on, and from its end, both at most `CHECKS_WAIT`, so
    attempts that fail again and again end in the job as well."""
    if not facts.leads:
        return state
    state = _waiting(state, NO_WHY)  # a read reason of stale facts is over (`_checks`)
    hold = facts.hold  # none while the hub could not read it: its own time counts then as well
    # a request whose job a session got gives no second one until it is gone (`_requested`)
    asked = tuple(one for one in facts.requests or () if one not in state.changes) if hold == CHANGES_REQUESTED else ()
    if hold in JOB_HOLDS and (hold != CHANGES_REQUESTED or asked):
        return _ask(state, now, make_id, hold, requests=asked, code=facts.merge_code)
    if hold is not None or facts.held:
        return replace(state, hub_since=None, stale_spans=())
    since, checked, merged = state.hub_since or now, _lost(state, facts.checked_at), _lost(state, facts.merge_ended)
    latest, until = since + CHECKS_WAIT, max(since, checked or since) + HUB_WAIT
    if now <= latest and (facts.checking or facts.merging):
        until = max(until, latest)
    elif now <= latest and merged is not None:
        until = max(until, min(merged + HUB_WAIT, latest))
    if now > until:
        return _ask(state, now, make_id, NOT_MERGED, code=facts.merge_code, merging=facts.merging, hub_since=since)
    state = replace(state, hub_since=since)
    if facts.merging or merged is not None or state.stale_spans:
        # an end the page cannot tell by itself (`nextstep._finished`)
        return _waiting(state, (_done_reason(facts), None, ()), until)
    return state


def _second_start(facts: Facts, state: State, now: datetime) -> datetime | None:
    """Since when the machine waits for the hub's second start of the lost light runs of the head (`Facts.timed_out`);
    None where none follows. The wait begins once for the first ones, stays the same while only some of them are still
    red, and begins anew for check runs lost since while no lost workflow was started once more yet
    (`Facts.first_loss`). That ends: each check run begins it at most once, and a workflow that was started again never
    counts as such a loss."""
    if not facts.timed_out:
        return None
    if facts.first_loss and not set(facts.timed_out) <= set(state.limited):
        return now
    return (state.limited_since or now) if set(facts.timed_out) <= set(state.limited or facts.timed_out) else None


def _second_end(facts: Facts, since: datetime) -> datetime:
    """Until when the wait for a second start that began at `since` lasts (`_second_start`): `RERUN_WAIT`, and not
    before the planner gives up the newest start it carried out (`Facts.restart_until`), so no fix comes beside a run
    that start just began, nor before the further one the planner still waits for the proof of. A head has at most
    `prflow.plan.RESTARTS` such starts, so the wait ends."""
    usual = since + RERUN_WAIT
    return usual if facts.restart_until is None else max(usual, facts.restart_until)


def _red(
    facts: Facts,
    state: State,
    now: datetime,
    make_id: MakeId,
    *,
    review: bool = False,
    comment_id: int | None = None,
    findings: bool = False,
    left: tuple[int, datetime | None] | None = None,
) -> State:
    """A check of the head is red (module docstring, point 6): the job `fix_checks` once per head, after the job
    `rerun` where the hub may re-run the red runs (ADR-1467), which is offered again first where it was lost with its
    session and never ran (`_rerun_again`); `review`: Review 1 of the head may still run (ADR-1478),
    so the fix job names run 1 and tells the session to end its review subagent; `comment_id`: Review 1 of the head
    found defects, whose review comment the same fix job names (ADR-1478); `findings`: the same while the record decides
    (`Order.findings`), whose review row names no comment; `left`: the review run whose subagent may
    still run and the start of its wait (ADR-1478) - kept with its tries (`State.running`) and named in the job `rerun`,
    whose session acts on that review's result; the fix job with run 1 ends Review 1. A fix job for the rows of the
    heavy runs alone says so (`Order.reason` `ROWS_OPEN`), since GitHub shows nothing of open ones. While the hub leads,
    a fix job nobody works on comes again on the same head (`_rested`, ADR-3364). The job names the refused rows
    of the head (`Facts.refused`); a row refused only after that job, or for another reason, gives a new one at once,
    and so does a database change notice that fails only after it (`Facts.notice`). The rows of the heavy runs are
    another cause than a failed light check, so each of the two gives its job also after one for the other: at once when
    the other cause ended without a new head and nobody works on the pull request any more (`_worked`; work the hub ties
    to no pull request, `Facts.untied`, holds it no more than it holds `_idle`; a job left to the session of today,
    `_left`, counts as worked on, and one that counts as lost, `Facts.lost`, does not), at the latest `CHECKS_WAIT`
    after the job before. "Once" is one job per cause: the same job offered again is a new delivery of it with a new ID
    and no further round (`_offered`), and the job for the rows counts one round per head, also when it returns after a
    longer wait for the checks or after a job for a light check (`State.rows_got`)."""
    why = ROWS_OPEN if facts.ci == ROWS_OPEN else None
    if why is None and _on_red_base(facts, state, now):
        return _based(state, now, left)
    if _fixing(state, FIX_CHECKS, comment_id, findings=findings):
        before = cast(Order, state.order)
        told = set(facts.refused) <= set(before.refused) and (not facts.notice or before.notice)
        works = _left(facts) or (_worked(facts) and not (facts.untied or facts.lost))
        if told and ((works and now - _began(state) <= CHECKS_WAIT) or why == before.reason):
            return _unpushed(facts, state, now, make_id)
    limited_since = None if review else _second_start(facts, state, now)
    if limited_since is not None and now <= (ends := _second_end(facts, limited_since)):
        # the hub starts a light run that nothing in the change ended once more, after a clean Review 1 of the head
        # (`agent_hub.prflow.plan`); one of them that passed meanwhile leaves the wait for the others as it is
        same = set(facts.timed_out) <= set(state.limited)
        waits = replace(state, limited=state.limited if same else facts.timed_out, limited_since=limited_since)
        # `nextstep` works out the usual end itself
        return _waiting(waits, (RERUN_PENDING, None, ()), ends if ends > limited_since + RERUN_WAIT else None)
    running, since = (None, None) if left is None else left
    kept = {} if running is None else {"tries": state.tries}
    # The budget applies also to retry candidates from an earlier build of the facts (ADR-1467).
    # Nor where the platform runs the light checks itself: its GitHub runs are no light checks (`light.PLATFORM`).
    # Nor after the hub's second start of such a run (`State.limited`): that start is the head's one retry.
    retry = not (state.limited or light.manual_retry(facts.repo) or light.platform_runs(facts.repo))
    if retry:
        state = _hub_retries(facts, state, now)
        rerun = _retried(facts, state, now, make_id, left)
        if rerun is not None:
            return rerun
    # the fix of a review's findings brings a new head, whatever the retry of this one says (`_rerun_held`): it waits
    # for no delivered job `rerun`, lost or not, nor for one these findings withdrew (`_undelivered`, reason 5); the
    # hub's own re-run keeps its bounded wait (`State.rerun_since`)
    fixes = comment_id is not None or findings
    until = None if fixes else _rerun_left(facts, state, now)
    open_ = bool(set(facts.rerun) & set(_awaited(state))) and now - _rerun_began(facts, state) <= RERUN_WAIT
    if fixes and (state.rerun_since is None if state.order is None else state.order.kind == RERUN):
        open_ = False
    if open_ or until is not None:
        # the re-run has not shown yet: the attempts the job named, or the hub re-runs itself, are still the red ones,
        # or the next session may still go on with the job
        if state.rerun_since is not None:
            until = _rerun_began(facts, state) + RERUN_WAIT  # the hub's own claim
        return _waiting(state, (RERUN_PENDING, None, ()), until)
    if review and running == 1:
        running, since = None, None  # the fix job ends Review 1 (`texts.STOP_REVIEW`)
    run, records = 1 if review else None, facts.records
    named = {"records": records, "findings": findings, "refused": facts.refused, "reason": why, "notice": facts.notice}
    again = why == ROWS_OPEN and _had_rows(state)  # the head's one job for its rows returns, in its round
    fixed = _round(state, FIX_CHECKS, now, make_id, counted=again, run=run, comment_id=comment_id, **named, **kept)
    return replace(fixed, running=running, running_since=since)


def _retried(
    facts: Facts, state: State, now: datetime, make_id: MakeId, left: tuple[int, datetime | None] | None
) -> State | None:
    """The red head with its job `rerun` (`_red`, whose `left` this is): the red runs are re-run once before the model
    looks at them (ADR-1467), without a round, since nothing is fixed, or that job again where it was lost with its
    session and never ran (`_rerun_again`). None where no retry is to be ordered."""
    running, since = (None, None) if left is None else left
    if facts.rerun and not state.reran:
        kept = {} if running is None else {"tries": state.tries}
        rerun = _order(state, now, make_id, RERUN, runs=facts.rerun, run=running, records=facts.records, **kept)
        return replace(rerun, reran=facts.rerun, running=running, running_since=since)
    lost = _rerun_again(facts, state, now)
    if lost is None:
        return None
    back = replace(_step(state, RERUN, now), tries=state.tries, running=running, running_since=since)
    return _offered(facts, back, replace(lost, run=running), now, make_id)


def _on_red_base(facts: Facts, state: State, now: datetime) -> bool:
    """The head waits for its base (`BASE_RED`): each of its red checks is red at the tip of the base as well, or has no
    result there yet and was red there when the hub last knew one (`_base_known`), and nothing of the head itself is
    refused. At most `CHECKS_WAIT` in all per head (`State.base_used`), and never beside a job `fix_checks` somebody
    works on; the job for the findings of Review 1 goes on beside it (`_judged`)."""
    if not (facts.leads and facts.base_checks) or facts.refused or facts.notice:
        return False
    order = state.order
    fixes = state.step == FIXING and order is not None and order.kind == FIX_CHECKS
    if fixes and not _idle(facts, state, cast(Order, order), now):
        return False
    if timedelta(seconds=state.base_used) >= CHECKS_WAIT or now > _base_end(state, state.base_since or now):
        return False
    return all(found == "red" or (found == "open" and name in state.base_names) for name, found in facts.base_checks)


def _base_known(facts: Facts, state: State) -> State:
    """The state with the red checks of the head that were red at the tip of the base when the hub last knew their
    result (`State.base_names`), kept in every pass and also while Review 1 or a job goes on: a tip without a result
    takes no name away, only a result that is not red does."""
    if not (facts.leads and facts.base_checks):
        return state
    red = {name for name, found in facts.base_checks if found == "red"}
    green = {name for name, found in facts.base_checks if found == "green"}
    names = tuple(sorted((set(state.base_names) | red) - green))
    return state if names == state.base_names else replace(state, base_names=names)


def _base_end(state: State, since: datetime) -> datetime:
    """Until when a wait for the red base that began at `since` lasts: what the head's earlier ones left of
    `CHECKS_WAIT`."""
    return since + CHECKS_WAIT - timedelta(seconds=state.base_used)


def _base_over(state: State, now: datetime) -> State:
    """The state whose wait for its red base, if it has one, is over (`decide`, `_checks_begin`): its time counts for
    the head's next one, so `CHECKS_WAIT` never starts again on the same head, and moves the one deadline of the wait
    for its checks (`State.checks_since`), which it was none of."""
    if state.base_since is None:
        return state
    used = state.base_used + max(0, int((now - state.base_since).total_seconds()))
    used = min(used, int(CHECKS_WAIT.total_seconds()))
    spent = timedelta(seconds=used - state.base_used)
    began = None if state.checks_since is None else state.checks_since + spent
    return replace(state, base_since=None, base_used=used, checks_since=began)


def _based(state: State, now: datetime, left: tuple[int, datetime | None] | None) -> State:
    """The wait for the red base (`_on_red_base`) in the step `checks`, without a job and without a round; `left` the
    review whose subagent may still run (`_red`), kept with its tries. A head that queued for its heavy runs leaves its
    place, but keeps its age in the queue (`State.queued_since`)."""
    if state.step != CHECKS:
        state = replace(_step(state, CHECKS, now), tries=state.tries)
    since = state.base_since or now
    if left is not None:
        state = replace(state, running=left[0], running_since=left[1])
    waits = _waiting(state, (BASE_RED, None, ()), _base_end(state, since))
    return replace(waits, base_since=since, queue_place=None)


def distance(facts: Facts, state: State) -> int:
    """How far the head is from its merge once its heavy runs have their rows, for their queue: nothing is left, its
    Review 2 is, or it waits for a person then."""
    review2 = _carried(facts, state, 2)
    return 2 * facts.held + (review2 is None or review2.result != NO_DEFECT)


def queued(before: State, after: State, place: int, now: datetime) -> State:
    """The decided state `after` without its job for the rows of the heavy runs, which another pull request of the task
    has: it waits in `checks` at `place` of the queue. `before` is the state the decision began with. A head that queues
    already keeps the start of its wait, and the review it left running keeps its tries."""
    here = before.head == after.head
    waits = here and before.step == CHECKS and before.queue_place is not None
    since = cast(datetime, before.since) if waits else now
    own = replace(_step(_withdrawn(after), CHECKS, since), tries=after.tries)
    return replace(
        _waiting(own, (HEAVY_QUEUE, None, ())),
        repeats=_repeats(own),  # the job that came again and its round are gone
        queue_place=place,
        queued_since=(before.queued_since if here else None) or now,
        heavy_rested=max(after.heavy_rested, cast(Order, after.order).rested),
    )


def granted(after: State) -> State:
    """The decided state `after`, whose new job for the rows of the heavy runs has its turn: it goes on with the times
    nobody worked on the job before (`State.heavy_rested`)."""
    order = cast(Order, after.order)
    rested = max(order.rested, after.heavy_rested)
    if rested == order.rested:
        return after
    given = replace(after, order=replace(order, rested=rested))
    return replace(given, repeats=_repeats(given))


def _hub_retries(facts: Facts, state: State, now: datetime) -> State:
    """The state of a red head whose one re-run is the hub's own (`Facts.hub_reruns`, after a clean Review 1, without
    which the hub re-runs nothing) or was already (`Facts.hub_reran`): its red runs count as re-run without a job
    `rerun`, and the wait begins. Once the hub no longer does it and never did, the job is the machine's again."""
    clean = facts.review1 is not None and facts.review1.result == NO_DEFECT
    if not (facts.hub_reran is not None or (facts.hub_reruns and clean)):
        return state if state.rerun_since is None else replace(state, reran=(), rerun_since=None)
    if state.reran or not facts.rerun:
        return state
    return replace(state, reran=facts.rerun, rerun_since=now)


def _awaited(state: State) -> Runs:
    """The attempts whose re-run the machine waits for: those of the job `rerun`, or of the hub's own re-run, which
    takes first attempts only (`agent_hub.prflow.runs.rerun`), so a later red attempt is fixed at once."""
    if state.rerun_since is None:
        return state.reran
    return tuple(item for item in state.reran if item[1] == 1)


def ordered_rerun(stored: Mapping[str, Any] | None, head: str) -> bool:
    """Whether the kept driver state `stored` (`State.json`, with the other pull requests' states of `store.OTHERS`)
    holds a job `rerun` of `head`: a session re-runs its red runs, so the hub does not (`agent_hub.prflow.live`)."""
    states = [stored or {}, *((stored or {}).get("others") or {}).values()]
    return any(
        found.get("head") == head and bool(found.get("reran")) and found.get("rerun_since") is None for found in states
    )


def _fixing(state: State, kind: str, comment_id: int | None = None, *, findings: bool = False) -> bool:
    """The session got the fix job `kind` for this head (and this comment, or while the record decides these findings
    of the Review 1 record, `Order.findings`) already."""
    order = state.order
    if not (state.step == STEP_OF[kind] and order is not None and order.kind == kind):
        return False
    return order.comment_id == comment_id and order.findings == findings


def _step(state: State, step: str, now: datetime) -> State:
    """A new step without a job; its wait reason, if any, is set by the caller (`_waiting`)."""
    return replace(
        state,
        step=step,
        since=now,
        tries=0,
        wait_reason=None,
        wait_code=None,
        wait_read=(),
        wait_until=None,
        held_run=None,
        merge_since=None,
        queue_place=None,
        hub_since=None,
        stale_since=None,
        stale_spans=(),
    )


def _waiting(state: State, why: tuple[str | None, str | None, ReadFacts], until: datetime | None = None) -> State:
    """The machine waits in its step without a job, for `why` (module docstring, "Silent waits"): a new reason or code
    is a new state, which `store.step` audits once; a changed failed read or end `until` (`State.wait_until`) alone is
    only kept. The end is cut to the milliseconds the kept state has, so the same end is no change in the next pass."""
    reason, code, read = why
    ends = None if until is None else until.replace(microsecond=until.microsecond // 1000 * 1000)
    held = state.held_run if (state.wait_reason, state.wait_code) == (reason, code) else None
    return replace(state, wait_reason=reason, wait_code=code, wait_read=read, wait_until=ends, held_run=held)


def _began(state: State) -> datetime:
    """When the step's wait began: the delivery of the job that started the step (a job waits for a session whose
    turn has ended, which can take long), else the step's own time (a step without a job: `checks`, `conflict` while
    auto-fix orders it). The machine decides only on a delivered job (`decide`), so a step's job has its delivery."""
    order, since = state.order, cast(datetime, state.since)  # every step after `start` has its time
    if order is not None and order.at == since:
        return cast(datetime, order.delivered_at)
    return since


def _rerun_began(facts: Facts, state: State) -> datetime:
    """When the wait for the re-run began: the delivery of the job `rerun`, also after the machine went back to the wait
    for a review the job left running (ADR-1478), whose step began earlier; else the step's start (`_began`). For the
    hub's own re-run the later of the first sight of the red runs and the hub's newest claim (`_hub_retries`)."""
    if state.rerun_since is not None:
        return max(state.rerun_since, facts.hub_reran or state.rerun_since)
    order = state.order
    if order is not None and order.kind == RERUN:
        return cast(datetime, order.delivered_at)  # the machine decides only on a delivered job
    return _began(state)


def _waited(state: State, now: datetime, limit: timedelta, reason: str, make_id: MakeId) -> State:
    """Wait in the step until `limit` after it began (`_began`), then ask the person. While it waits, a wait reason
    from before is gone: a fix job's wait has its job as the reason (`conflict`, `fixing`), and `checks` names its own
    reason right after (`_checks`)."""
    if now - _began(state) <= limit:
        return _waiting(state, NO_WHY)
    return _ask(state, now, make_id, reason)


def _unpushed(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The wait for the new head of a fix job: `NO_PUSH` after `FIX_WAIT`, but not while work on the pull request goes
    on, at most `CHECKS_WAIT` after the step began - as long as one check run may last. The session that waits for a run
    pushes its result: its head is not missing. `DELIVERY_BOUND` after the end of an operation or a check run is its
    time to do so; the end of a subagent wakes the session at once. While the hub leads, the step's own job never ends
    in `NO_PUSH`: it is ordered again (`_rested`)."""
    again = _rested(facts, state, now, make_id)
    if again is not None:
        return again
    waits = now - _began(state)
    if waits > FIX_WAIT and waits <= CHECKS_WAIT:
        if facts.checking and not _worked(facts):
            return _waiting(state, (CHECKS_PENDING, None, ()))
        ends = [at for at in (facts.operated_at, facts.checked_at) if at is not None]
        if _worked(facts) or (ends and now - max(ends) <= DELIVERY_BOUND):
            # the step's own job comes again earlier (`again_at`), which the field works out itself
            until = None if _rests(facts, state) else _pushed_until(facts, state)
            return _waiting(state, (WORK_RUNNING, None, ()), until)
    if _rests(facts, state):
        return _waiting(state, NO_WHY)
    if waits > FIX_WAIT:
        return _ask(state, now, make_id, NO_PUSH)
    until = _pushed_until(facts, state)
    return _waiting(state, NO_WHY, until if until > _began(state) + FIX_WAIT else None)  # else the job tells the end


def _worked(facts: Facts) -> bool:
    """Work of the task goes on that may push the new head of a fix job (`_unpushed`)."""
    return facts.operating or facts.helping or facts.helper_busy_since is not None


def _pushed_until(facts: Facts, state: State) -> datetime:
    """Until when `_unpushed` waits for the new head while the facts stay as they are: for work or a check run until
    `CHECKS_WAIT` after the step began, else until `FIX_WAIT` after it and `DELIVERY_BOUND` after the newest end."""
    began = _began(state)
    if _worked(facts) or facts.checking:
        return began + CHECKS_WAIT
    ends = [at + DELIVERY_BOUND for at in (facts.operated_at, facts.checked_at) if at is not None]
    return min(max(began + FIX_WAIT, *ends), began + CHECKS_WAIT) if ends else began + FIX_WAIT


def _round(
    state: State, kind: str, now: datetime, make_id: MakeId, *, counted: bool = False, **params: Any
) -> State:  # fmt: skip
    """A job that fixes something: one round more, or the person after `ROUNDS`; with `counted` one whose round the
    head counted before, which adds none."""
    if counted:
        return _order(state, now, make_id, kind, **params)
    if state.rounds >= ROUNDS:
        return _ask(state, now, make_id, ROUNDS_REASON)
    given = _order(state, now, make_id, kind, **params)
    return replace(given, rounds=state.rounds + 1, total=state.total + 1, spent=state.spent + 1)


def _ask(state: State, now: datetime, make_id: MakeId, reason: str, **params: Any) -> State:
    return _order(state, now, make_id, ASK, reason=reason, **params)


def _order(state: State, now: datetime, make_id: MakeId, kind: str, *, tries: int = 0, **params: Any) -> State:
    """A new job of `kind` for the head; it replaces the state's previous one. The job for the rows of the heavy runs
    comes only after every light check of the head passed, so none waits for its first run any more (`fork_wait`)."""
    order = Order(id=make_id(), kind=kind, head=cast(str, state.head), at=now, **params)
    # a job is the reason now: the wait reason of the step before is cleared
    return replace(
        state,
        step=STEP_OF[kind],
        since=now,
        silent_since=None,
        tries=tries,
        order=order,
        rows_got=_had_rows(state),
        fork_wait=state.fork_wait and not rows_job(order),
        wait_reason=None,
        wait_code=None,
        wait_read=(),
        wait_until=None,
        held_run=None,
        merge_since=None,
        queue_place=None,
        queued_since=None,
        hub_since=None,
        stale_since=None,
        stale_spans=(),
    )
