# ADR-4700: A turn that hangs, a job nobody takes and a review without a device

Status: Accepted (2026-12-31).
Amends [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md) (point 3: what keeps a session from being replaced) and [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md) (decision 1: what holds the repeat of a job).
It also amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (the reasons of the waits) and [ADR-3368](3368-every-open-pull-request-shows-its-next-step.md) (the steps shown).
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): point 5 is generalised for the target design to every finished subagent, whoever leads its pull request (step 2 of ADR-5806).

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: While the hub leads the pull requests of a workgroup, a session's turn without any sign of work for two hours counts as ended, and the session is replaced for the job that waits.
  A review without a device, a refused review and a job that waits for the end of a turn are named as what they are, and none of them costs a try or an alarm.

(Numbered after its pull request, `adr/README.md`.)

## Context

An investigation of the working mode `coordinator` found six ways in which a pull request rests although the hub leads it, or in which the hub names something that is not so.

- Once the head had a Review 1, nothing bounded the session's own open turn: every wait and every repeat was judged only after its end, and a job that writes the head waited for it (`Order.parked`).
- A session that did not take its job stayed as long as any subagent of the task ran, and its 15 minutes began again after each one.
- A review subagent that only waited for a device counted as a running review; after four hours a second one was ordered beside it.
- A review whose subagent a limit refused counted as a try, and finished review subagents that nobody stopped helped to fill that limit.
- A job that waited for the end of a turn was audited as `undelivered`, and a stop a session worked on was called `person_asked`.
- A delivered fix, conflict or `ask` job that a session dropped came again only once all other work of the task had ended, at the latest after six hours: a test run or a subagent of another pull request held it.

## Decision

All points hold only while the hub leads the workgroup (`hub.wg_hub_leads`); without it every step is as before.
Each pass reads the setting anew: a job ordered while the hub led follows the old conditions too once it is off.
There is no feature switch.

1. **A turn that hangs counts as ended** (`store.hung`).
   The main session is `working`, and for two hours (`FIX_WAIT`) it made no model request, no session of the task changed its state, and no operation and no push of the task began or ended.
   It never counts while an operation of the task has not ended (a test run among them), while a subagent runs or waits for a device, while the session waits for a quota, or while its device is away or came back less than 15 minutes ago.
   The hub then decides as after the end of the turn.
   A job that waits replaces the session at once, by the replacement of ADR-3370 (`untaken.replaced`), audited `turn_hung`.
   Without a job nothing is replaced: there is nothing to hand over.
2. **Only the session's own work keeps it** (`untaken.able`).
   An operation of the session itself does, for at most six hours (`CHECKS_WAIT`) after the job was offered.
   A subagent does not; one on the same device ends with the session, as with every session that ends.
   What keeps the hub from the replacement stands on the job (`Order.held`): `session_busy`, `session_paused`, `session_updating`, `session_offline` or `no_device`.
   The audit has one row for each new one, and the next step of the pull request shows it.
   It is cleared once the session has ended.
   Since 2027-01-01 `session_busy` also names a turn that has not taken a job within 15 minutes, for example one that hangs: until point 1 ends it, nothing else said why the job waits.
   A `parked` job (point 6) keeps its own name.
3. **A review that waits for a device is named `review_waits_device`.**
   No second one is ordered while it waits, and its four hours (`REVIEW_WAIT`) begin with its first turn.
   One the session started itself is tied to no head by a job, so it holds the first job for at most four hours after its creation while it waits (ADR-3486 point 10).
   One created before the result of Review 1 is no Review 2: it holds neither Review 2 nor the job for migrations in its place, however long it waits.
   A Review 1 that runs on after its result hides no Review 2 that waits for a device: the newest review after that result decides.
   The list of open pull requests names the waiting review also beside a test run or other work of the session on that pull request.
4. **A review a limit refused is no try.**
   The job comes again after 15, 30, 60 and then every 120 minutes, and the number of tries stays.
   Until then the wait is named `review_refused`, never as a review that runs.
   It is named so also beside an operation of the task that goes on, because no reviewer runs; that operation still keeps the run open as before, at the latest for its four hours.
   Only the refused start of the review counts: a review that was refused a subagent of its own ran, so its end without a verdict is a try (`store.Touches.reviewer`).
   The entry on GitHub (ADR-2915) names this wait and the one of point 3 for Review 1 as the page does.
5. **The hub ends a finished review subagent** (`agent_hub.coordinator.given`).
   It gave its verdict in its newest turn, rests for 15 minutes, and has no operation and no subagent that goes on.
   Its answer and its record stay; only its place among the live sessions of the task becomes free.
   None ends while its parent has a `subagent.instruct` that goes on or ended less than 15 minutes ago, because the hub cannot read which subagent it is for.
   The texts of the session say that a further review then needs a new subagent.
   Amended 2027-01-02 ([ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109)): the rule is generalised for the target design to every finished subagent, also where the hub does not lead the pull requests.
   This replaces "The hub ends a finished review subagent" and the condition "It gave its verdict in its newest turn".
   The hub ends a child that has rested since the delivery bound and has worked, with no open operation, no live child, no open or recent instruction, no due model retry and no attached terminal (step 2 of ADR-5806).
   The last sentence is replaced with step 5: a further instruction then starts a successor from the child's archive, and no new subagent is needed.
6. **A job that waits for the end of a turn is `parked`.**
   It is never `undelivered` meanwhile, and the time of its delivery begins when the turn ended (`Order.offered`).
7. **A stop a session works on is `session_asked`.**
   Since ADR-3398 the job `ask` goes to a session, not to a person.
   States and audit rows that hold `person_asked` are still read.
8. **Only work of the pull request holds the repeat of its job** (`store._may_work`, `machine._idle`).
   Its work is what the hub ties to it, the running turn that got the job, and a subagent started for the job before its first push, with its operations.
   Such work holds the job as before, at the latest until six hours after the delivery.
   Work of another pull request holds nothing.
   Work the hub can tie to no pull request holds the job no longer than the growing time of ADR-3364, first 15 minutes after the delivery and after the last turn on the pull request.
   A state change of such a subagent does not begin that time again (`Work.rested_since`), and such work does not hold the job for the other cause of a red head either (`machine._red`).
   It needs no bound of its own: one counted from each new operation or subagent would begin again and again in a task where something always runs.
9. **The waits of [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md) (amendment of 2026-12-31) and the pause of [ADR-4718](4718-every-round-of-a-pull-request-counts.md) cost no round and hold only what they name.**
   - A head that waits for its turn for the heavy runs, or for a base that is red itself, counts no round, and no time of a job runs for it.
   - The pause after many rounds holds the first Review 1 of a head and the job for migrations that comes in its place, never a conflict.
   - A job for the heavy runs in a turn that hangs is judged as after the end of that turn (point 1), so it keeps the queue no longer than any job nobody works on.
   - A job that is parked (point 6) keeps its turn in the queue for 15 minutes, then the next pull request goes first.
   - A pull request read as closed that was opened again during the pass, or whose session may still be in the turn of its job, keeps its turn in the queue (`store._turn_taken`).
   - The job for migrations does not overtake a review that waits for a device (point 3): the four hours of that review begin with its first turn here too.
10. **A job lost with its session comes again within minutes** (`store._lost`, `machine.Facts.lost`; added on 2027-01-01).
    A delivered job whose session ended came again at once only while no other main session of the task existed.
    With a successor nothing saw the loss, and a review job waited its four hours behind any work the hub can tie to no pull request.
    - The successor may go on with what it took over, so the job is left to it for the first 15 minutes of its first turn (`DELIVERY_BOUND`).
    - Until then nothing else orders it again either, also when the successor works on another pull request: a review run does not count as ended, which would cost a try (`machine._left`).
      That holds for every job, also for `ask` and for one that was offered twice already.
      No other job takes its place that would not take it from a session at work, so the job for the other cause of a red head waits as well (`machine._red`).
      What the job does not name yet, such as a conflict or a row refused since, is ordered at once, as beside a session at work.
    - A successor that has not begun its first turn has the job too (`Facts.starting`), because its 15 minutes have not begun.
      A start that never ends holds the job no longer than the longest wait of its step: `REVIEW_WAIT` for a review, `CHECKS_WAIT` for every other job.
      That holds also where the task's last job was for the same pull request: a session that has not begun has no turn that could hold the machine (`Facts.turn_ended`).
    - After that the job is offered again as an interrupted one: at most twice (`REOFFERS`), without a new round and without a try of the review.
    - A job `rerun` is not offered again once its retry has shown: the newest run passed, or a later attempt failed and gets its fix.
      It names only the runs that are still red, and ends also when that result comes before a session confirmed it, on its first offer as well.
      It is offered again only while a run it names is proven red at the attempt it names, since GitHub starts the newest attempt once more and an offer without that proof could start a third one (added on 2027-01-02).
      When another check is red beside its runs the head can have no retry any more, so its fix follows at once, whichever attempt is red.
      While a check runs, the facts are stale or a read of the triage failed (`unread`), nobody knows the attempt: the job waits for the next facts, at the latest until six hours after its delivery (`CHECKS_WAIT`).
    - While a job `rerun` is left to the successor, or waits for a check run or that proof before it is offered again, neither `fix_checks` nor the wait for the checks takes its place (`machine._rerun_left`).
      While nobody knows the result of the checks no review takes it either, also when Review 1 of the head is still missing (`machine._rerun_held`).
      Only what brings a new head anyway goes first: a conflict, a review with defects, and migrations that no longer fit the base.
      So the one fix of a red check and of the findings of Review 1 goes before the lost job, whether the red attempts are known or not, and it does not wait the 15 minutes for the retry of a delivered job to show either.
      Checks that are held or have no run end that wait, and the 15 minutes for them begin (`LIGHT_WAIT`).
      The wait counts as the head's wait for its checks, from the delivery of the job or from where that wait began before it (`State.checks_since`), so no second six hours follow it.
      A deadline that began before the job does not cut it short: the head would lose its one retry to a single pass with stale facts.
      When such checks or a review moved the head on to another step meanwhile, the retry that never ran is offered from there once the triage names the same attempt as red again (`machine._rerun_again`).
      A red head whose triage did not read waits for it there as well, until the same end.
    - A job `rerun` no session got yet is hidden while nobody knows the red attempts (`machine.hidden`): no device gets it and no session is started for it.
      One offered again after its loss is hidden also until facts from after that offer name the run as red (`machine.proves`): its session may have started the retry just before it was lost, and GitHub's events come late.
      The time until which facts prove GitHub's state stands still while GitHub sends nothing, as at night, so facts built at least `RERUN_WAIT` (15 minutes) after that offer count as well when they still name the run as red.
      The hub builds usable facts anew within 10 minutes (`machine.FACTS_AGE`), so while it reads the head as red the job is shown 25 minutes after the offer at the latest, and the wait names that end.
      Each pass takes the runs that are red no more out of the job, also while it is hidden, and the device gets it only while every run it still names is red (`machine.stands`): a run that passed is never retried with the others.
      A hidden job takes no place in the device's list, and only a pass shows it again: that pass tells the device, as does one that takes runs out, and none tells of a job while it is hidden (`notices.coordinator.listed`, `store._rows`).
      This holds for a job for the rows of the heavy runs that stale facts hide as well.
      The device gets neither of the two jobs once the pull request has another head, also where the wait for the proof is over (`store.rows_waited`).
      The findings of a review withdraw one offered again after its loss, or hidden until then, also when they arrive together with that proof; one on offer for the first time stays.
      `machine._undelivered` holds every reason that ends, hides or shows a job no session got, in one order.
      This is the only wait for that later proof, so the loss itself is judged without it.
      The job keeps its ID and is shown once it has the proof; the wait has the reason `rerun_pending` and ends six hours after the pass that hid the job, or after `LIGHT_WAIT` where nothing makes the checks green.
      Then the job is on offer without that proof, as before this rule, until a pass has it (`machine.Order.unproven`); only after such a pass can six new hours begin.
    - A job for a red light check alone is not offered again once every light check passed: the job for the rows of the heavy runs takes its place where these are open, else the next step of the head (`machine._checks_passed`).
      One offered again after its loss while the check was red is withdrawn when they pass before a session got it.
    - A review that may be its answer still holds a review job, and 15 minutes after its end: one the hub ties to the pull request, or one it can tie to none that was created before those first 15 minutes were over.
    - A review created until the result of Review 1 is no answer to a job for Review 2, so neither one that runs on nor its operations hold a lost Review 2; the list of open pull requests shows the same.
    - A job that writes the head waits for the work of its pull request, for a subagent started for it and for a turn of the successor that may be on it.
    - All other work of the task holds nothing, and a conflict that is over is not ordered again.
    - A job that writes the head also waits for a check run of its head, at the latest until six hours after the delivery (`CHECKS_WAIT`).
      A review needs no check, and where no main session is left the job is offered at once as before.
    - What the step waits for decides, not the kind of the job: while it waits for a review that a job for a red check left running, the job is judged as a review job (`Touch.review`).
11. **A subagent that may be for one of several jobs holds each of them** (`store.Touches.may_fix`; added on 2027-01-01).
    The hub gives the jobs of several pull requests in one prompt or shortly one after the other, and only a push tells which one a subagent works for.
    - Before, such a fix held none of them or only the newest job, so a job came again after 15 minutes while its fix still ran, and a second fix began beside it.
    - Now a subagent that is no review and has no head yet holds every delivered job that waits for no review, also `ask`, and was delivered before the subagent was created.
    - It holds no job that already began a subagent of its own, and none when the session itself wrote another pull request last.
    - It holds a job for at most two hours after the delivery (`FIX_WAIT`), and 15 minutes after its own end within them, so a job the session dropped still comes again.
    - It holds a job lost with its session (point 10) in the same way, whenever within those two hours the successor started it.
      The 15 minutes after its end stop at those two hours there too, and the list names that time.
    - The list of open pull requests shows the end of those two hours, not the six hours of point 8.

## Consequences

- The JSON of `hub.task_mode.driver_state` gets two optional fields of a job, `offered` and `held`, written only when they are set; no table, column or route changes.
- The audit action `task.mode_driver` and the steps of the list of open pull requests get new words (contracts/changes/ADR-4700.md).
- A pass reads for a working session two rows by their keys; the signs of the whole task are read only when the session itself has shown none for two hours.
- A turn that computes locally for two hours without a single model request, operation or subagent is taken for one that hangs; its last checkpoint is kept and the next session goes on from there.
- The end of a finished review subagent is a change of the task's sessions, so the quiet time of a job nobody works on may begin once more, by at most 15 minutes, when the hub ties that review to the pull request.
- When one prompt brings the jobs of several pull requests, the hub cannot tell which of them a subagent started then works for until its first push.
  It holds each of them for at most two hours (point 11), so a job the session dropped beside the fix of another one comes again after two hours instead of 15 minutes.
  A fix that runs longer than that may be given a second time; the job says that it came before.

## Alternatives considered

- **End the session in the watchdog of the failover**: it would also end sessions of tasks the hub does not lead, and there would be two ways to replace a main session.
- **Order a second review beside one that waits**: both would run once devices are free, and both would be paid.
- **Raise the limit of live sessions**: finished reviews would fill the new one as well.
