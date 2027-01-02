# ADR-4685: The end or the loss of a step wakes its task exactly once

Status: Proposed (2026-12-31).
Amends [ADR-4581](4581-a-task-works-while-anything-of-it-works.md) (the wake after an operation, the bound of `executing`), [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md) (a resting session with open work).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (rule 6 with the reasons `blocked/wake_undelivered`, `blocked/wake_pending` and `blocked/wake_unknown`) and [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) (section 2, the records the supervision acts on).

- [KONZEPT](../KONZEPT.md): [E-106](../KONZEPT.md#e-106) (a wait is neither work nor an end), [E-76](../KONZEPT.md#e-76) and [E-88](../KONZEPT.md#e-88) (the hub coordinates, a device does not), [E-66](../KONZEPT.md#e-66) (the hub deletes nothing)
- Deviates from DESIGN.md: no
- Summary: The hub writes the durable ping of a step's end for the newest main session of the task, whoever ended the step and whatever became of the session that asked for it.
  A step that is lost ends within a bound, a wake has at most three attempts, and a wake that reached nobody is stored with its reason and shown on the task.
  No device needs a new version for it.

(Numbered after its pull request, `adr/README.md`.)

## Context

A main session ends its turn while a step of it runs - a test run, a review, a wait for checks, a turn of a subagent - and relies on being woken by its end.
On 2026-12-31 three tasks were found that stood still until somebody wrote to them.

Who woke a task before this change:

- The runner of the session that requested the operation decided the wake and kept it in its own database (`agent_runner.pings.wake`), only for that session, and for an hour.
- The hub knew every end (signal `operation.finished`) and told nobody.
- A session that ended while its step ran was the only one its runner would have told, so the wake was lost with it: when the watchdog ended it, when its agent exited, when its device failed or restarted, and when the task moved.
- The hub repeated the last instruction of a resting session with open work only for two causes (`stalled` in a resume, and `agent_exited`), and never for a resting session whose device failed.
- An operation in `executing` on an online device whose executor was gone never ended, so its task waited for it without a limit.

What the three tasks show:

- `01a2c6b7`: its main session rested for a test run that really ran for 42 minutes.
  No wake was due while it ran, and its end woke the session.
- `01a2c75a`: its main session rested for a test run when the hub ended it `stalled`; a row of attempts stalled after it.
  The run failed for want of a work VM in between, and the session that worked at last was never told.
- `01a2c659`: its main session rested for a subagent when the hub ended it `stalled`.
  The subagent was stopped with it, its test run failed for want of a work VM, and the row of attempts knew of neither.

## Decision

### 1. The hub writes the ping of an operation's end

- In the transaction that ends an operation the hub writes a row of `hub.session_ping` (kind `operation.finished`) for the newest main session of the open task, when a main session of the task requested the operation (`agent_hub.notifications.steps.operation_ended`).
- This is the mechanism of the whiteboard pings: the device finds the row in the section `pings` of its desired state, stores it, wakes the resting session and acknowledges with `ping.delivered`.
  Every runner in use does this already, so no runner changes.
- For the session that requested the operation the ping has the ID the runner gives its own ping, so a device that holds both holds one, and an end that arrives twice writes one.
- The hub asks nobody while the requesting session works and its runner reported the end: the runner's own ping reaches it with its next tool call.
  It keeps the ping all the same when the operation ran longer than the session waits for it (20 seconds): without an attempt, without an audit row and not listed to the device, which has it already.
  When the session rests before it saw the ping, the job wakes it after 2 minutes; when it is lost, the ping counts as open work and goes to the next main session.
- When the hub ended the operation itself, no runner tells it, so the session is told also while it works.
- An operation that asks a person, or whose end gives nothing to do (`steps.QUIET`), wakes nobody, as at the runner.

### 2. A session that ended hands its pings on

- The ping for a session that has ended waits, and every new main session of the task takes over the pings no earlier one was told of (`steps.carry`), whoever creates it: the watchdog, a device failure, a prompt or a retry.
- A resting main session that waited for work and is lost for any cause the platform answers for gets an attempt with its last instruction again (`recovery.repeats_open`), no longer for two causes only.
  The successor after a device failure follows the same rule.
  So does the successor of a session moved off a device with an outdated runner; the device state then lists it in `failovers`, because a runner delivers an instruction it holds as accepted only to a listed session.
- The new session reads the result of a step an earlier session requested on another device: `get_operation` takes it from the hub's registration and the signed result event (`agent_runner.queries.elsewhere`).
  It answers an end the hub itself set the same way instead of `pending`.
  An operation that ends on the session's own device while the hub is asked is answered from that device, with its whole result.
  A runner of before this addition answers `not_found` or `pending`, and the session goes on without the result.
- A retired device without another one for the task leaves the task waiting as before ([ADR-1006](1006-retiring-a-device-that-will-not-return.md)); its pings reach the next main session.

### 3. The loss of a step is an end

- The job `operations.expire` ends an operation that has been `executing` for longer than any work of its type takes: 4 hours after the hub received `executing`, 10 hours for a test run (`jobs.TEST_LIMIT`), and 24 hours for the types that wait for a subagent, a person or an ordered machine (`jobs.LONG_TYPES`).
  It ends `expired` with `timeout`.
- A wait for GitHub's quota takes at most two hours, so 4 hours end no running work of the other types.
- The runner attempts a test run up to four times, each with at most 15 minutes in the queue and 90 minutes in its VM; with a wait of two hours for GitHub's quota that is 9 hours.
- The bound is an assumption, and a runner may still report the real end after it.
  `succeeded` or `failed` then replaces the `expired` the hub had set, with the reported error code, and the task is told once more under an ID of its own, also while its session works.
  It is not told twice when nobody has read the operation for the first ping yet: that wake reads the real result.
- An `expired` a device reported stays final, and so does that of `mac.request`, whose booking the hub voids with it.
- An operation of a failed device ends `failed` with `device_failed`, as before, and now wakes its task.

### 4. A wake has a bounded number of attempts and an end

- The first attempt goes out with the commit.
  The job `notifications.wake_steps` asks again after 2 minutes and after 10 more, until the device acknowledged the delivery.
- Two things prove that the session was told: that acknowledgement (`ping.delivered`), or a read of this very step with the tool the wake names, in a turn that began after the ping was written.
  A turn the hub hears of proves nothing: a device that was away reports the beginning and the end of an old turn and the end of the step in one batch, all received at once.
  The session journals the delivery in the turn that shows it, so the acknowledgement arrives before the end of that turn.
  The prompt that wakes the session for a ping names the end itself, so the device acknowledges the ping when the session accepted that prompt (`agent_runner.pings.session_state`).
  This counts also when its virtual machine does not hold the ping, because the session moved to another one or was resumed before the ping was sent.
  No other accepted prompt acknowledges a ping.
- 10 minutes after the third attempt the hub gives up and stores `undelivered` on the ping.
- A runner of before that acknowledgement tells the hub nothing when its virtual machine accepted the wake without holding the ping, and it never hands the same wake over again, also not after its update.
  It reports the reads of its session all the same (`read.session.get_operation` or `read.session.get_subagent_result` with the step as the target).
  - Such a read ends the ping as delivered when it arrives, during the attempts and after the hub gave up (`steps.read_open`, `steps.told`).
  - It counts also when the read log only counts it, because the session polled the step within the window before (one hour for an answered read, ADR-063 §3).
  - A device reports in its order, so the read belongs to the newest turn the hub knows, also within one push; a read of before the turn proves nothing.
- Before the hub gives up, for either reason, it looks for a turn that a prompt of the platform started after the ping was written (`working` with `platform_prompt`, `steps._turn_read`, `steps._settle`).
  - With such a turn and a read after it that an earlier hub only stored, the ping ends as delivered.
  - Without such a read the turn may have been one of another prompt, for example a conflict notice or a continuation: the hub ends the ping and asks once more with a second one of another ID, which every runner takes for a new ping and delivers to the present virtual machine.
  - The second ping has attempts and an end of its own and is the last, so the same end never gets a third.
    A turn proves nothing for it either: without a proof it ends with its reason stored and shown, whatever turns followed.
  - Without such a turn the wake did not arrive, and it ends with its reason stored and shown.
- A late proof settles a wake the hub gave up: the read, or the acknowledgement of the first or of the second ping, each of which ends both.
- A turn counts when the hub received its beginning after it wrote the ping and it began after that by the clock of its device, or was reported within a minute of its own time.
  So an old turn that a device away reports late proves nothing, and neither does a clock that is off by less than a minute hide a turn.
- No attempt counts while the session starts, holds its prompts on purpose (credit, budget, model quota), or while its device is offline; after an hour offline the hub gives up with `device_offline`.
  The first attempt is no exception: a wake written then has none yet, is listed to the device all the same, and the job asks for the first time once the session can be woken.
- A task whose wake the hub gave up shows `blocked/wake_undelivered` until the session was told, or until it begins a turn that no prompt of the platform started, by the clock of the hub and by that of its device: a turn of before that is reported late does not clear it.
  A turn of a platform's prompt, such as a conflict notice, does not clear it either, since it told the session nothing of the step.
- Such a ping stays in the desired state, and the next main session takes it over, so a device that comes back still delivers it.
  This holds also for a wake without an attempt, whose device stayed away before the hub asked once: no device may ever have had it.
  A ping with attempt 0 is one the hub only keeps and is not listed; when the hub gives it up, it stores no attempt instead of 0 (`steps._stop_asking`), which is listed.
- The desired state lists at most 1,000 pings of a device (`pings.undelivered_read`), and no kind and no session may hide another one for good.
  Wakes and whiteboard pings take turns, and of each kind every session has its turn, the newest ping first, since the device keeps a ping it was sent once.
  The ping that a person closed an open step of the session counts as a wake, although its kind is the whiteboard's, because the runner wakes the session for it.
  What no session takes now gets only the room that is left: the wakes the hub gave up, and the pings of a session that holds its prompts on purpose, whose wakes stay open without an attempt and without an end.
  When the hold ends, the job asks for the wake, and its ping is among the first again.
- This order fills three quarters of a full page; alone it would list the same page for ever while no session on it acknowledges anything.
  The last quarter goes through all the pings the order leaves out, whatever their kind, 250 at a time.
- **The order of that quarter is fixed to the ping itself** (amendment of 2027-01-01, #5270): its session, then its time, then its ID, which never change.
  No ping has a rank in it, so no ping that comes, goes, is held or is released moves another one.
  - The hub keeps per device where it is (`hub.device_ping_turn`): a turn shows the pings after a certain ping for at least 90 seconds, and the first read after that goes on after the last ping the turn showed.
    The read stores the next turn before its answer and never waits for another hub that stores one for the same device: it then stores nothing, and the next read finds what is left to store.
  - A round takes only the pings written until it began, so arrivals cannot make it longer; they have their turn in the next round.
  - While a turn goes on, its end only moves back, when pings of before came in.
    So the quarter never goes past a ping that was not on every page of the turn.
- **What a listing proves.**
  A runner stores the pings of a state in one of the last steps of a run, so a listing counts only in a state the runner applies; a page it reads while a longer run goes on is replaced by the next one before that.
  One applied page is enough, because the device keeps a ping it stored.
  A runner reads 30 seconds after the end of its last run, so with runs of up to a minute it applies a page of every turn, and the bound below holds for it.
  The hub does not hear which page was applied: for runs that always take longer than a turn there is no fixed bound.
  The first turn of a round therefore lasts 90 or 180 seconds by chance, so such a device does not miss the same turns in every round.
- **When the hub writes.**
  The read itself writes nothing; when the turn changes, one row follows in a short transaction of its own before the answer, at most once in 90 seconds per device, and again when the end of a turn moves back.
  While the page holds every ping, nothing is written at all.
  The write replaces only the turn the read found, so two reads at once, also of two hub processes, move on one turn and not two.
  A restart changes nothing; a restored hub has no row and begins a round.
  When the write fails, the hub logs the fault and the device gets its state all the same; the next read finds the same turn to store.
- **The ping that a step was closed** carries the end of its step (`step_ended_at`), so the kind on the page is a matter of the ping's own row and an index can hold it.
  Before, the page looked for a task with the ID the ping names.
- **Rejected ways for that quarter:**
  - The rank of a ping among those left out, with the turn from the clock (the rule until #5270).
    One ping that comes and goes moves all behind it by one rank; in step with the reads this hides a ping on the edge of a turn for ever.
    It also counts the whole backlog for each request.
  - A turn from the clock and from a hash of the ping, without a stored position.
    Nothing is written, but the number of turns must follow the backlog, which has to be counted, and a hash takes an unequal number of pings per turn, so a turn can hold more than its quarter shows.
  - A position taken from the clock in the order of the IDs.
    The pings of a device have no index of their own, since a ping names its session and a session changes its device.
  - The device on the ping row, kept by triggers.
    It gives that index, but each move of a session writes all its open pings, and a move and a new ping can miss each other.
  - The runner names the last page it applied.
    That alone would give a bound for runs of any length; it needs a new field of the contract and a new runner, and the older ones would stay without a bound.
  - A larger page.
    It moves the limit and keeps the fault.
- Each attempt writes the audit row `session.wake` with its cause (`ended`, `carried`, `missed`, `again`), and giving up writes `session.wake_undelivered` with the reason.
  Its `attempts` is 0 when the device went away before the hub asked it once.
- The job handles every ping in a savepoint of its own, so a fault of one, such as a refused audit row, is undone and logged alone and stops no other.
  The fault counts as one of the three attempts; after the last one the hub gives up as above, but without the audit row and without a look at the turns of the session, which may be what fails.

### 5. The safety net for the turns of subagents

- The end of a subagent's turn is told by the runner at once, as before.
- The job looks for a turn that ended at least 3 minutes ago while the parent rested and of which the parent was not told, logs each as a defect of that path (`agent_step_wake_missed_total`) and writes the ping.
- It reads a subagent once after each of its transitions.
  Up to where it looked is stored (`hub.step_wake_cursor`), so neither a restart nor an outage of any length loses an end; only without that row, in the first pass ever, it looks back an hour.
  A pass that found something stores that beginning before it writes, so a first pass that is full or does not finish leaves the next one the same hour and no end falls out of it.
- A parent whose device reports its rest late still counts as working in that pass.
  When a rest arrives more than a minute after its own time, the job reads the subagents that had a transition after that rest once more, however long ago they ended.
  The report alone decides the pass: a subagent suspended since then is read all the same, because no later pass looks at that report again.
  Whether the parent rested before the end then follows from the clock of its device, not from the time of the report; a smaller delay cannot be told from two clocks that differ and is judged by the time of the report as before.
- A stop by the model provider is never the end of a turn for the job, however long ago it was, since the runner may still continue it; the job therefore depends on none of the runner's waits between its attempts.
  When the runner gives the turn up it ends the subagent's session, and the job finds that end like any other.
- It leaves out turns a person typed, subagents the parent stopped itself, and those the hub starts again elsewhere.
- The hub cannot read which subagent a stop names, since the parameters are sealed.
  It counts a subagent as stopped by its parent when the hub routed the accepted stop to it on another device, or when it is the only one that ended, by the clock of the device, while a successful stop of the parent was carried out.
  In every other case it tells the end: one wake too many costs a turn, one too few the task.
- The runner derives the ID of its own ping from the instruction, which the hub cannot read either, so the hub's ping of the same end has another ID.
  The device recognizes both as one end (`agent_runner.pings.same_end`): it keeps one ping, wakes once and acknowledges both IDs, at once when the session saw the end before.
  An ID of the hub stays with the ping that took it, also when the hub lists it again after the subagent got another instruction: it makes no second ping and never becomes the end of the newer turn.
  An older runner keeps two pings, so there the same end can cost a second turn.
  It also reports no delivery for an accepted wake alone; section 4 says what the hub reads instead.

### 6. No mode and no setting

- Everything above acts for a task without a working mode in a workgroup without a setting, and reads neither to decide a wake.
- A task a person put into the working mode that has a driver of its own is left exactly as it was: that driver wakes it, so no ping, no bound of `executing` and no further repeated instruction applies to it (`sessions.derive.moded_sql`).

### 7. The wait for the wake is shown as what it is

- Between the end of the step and the next turn no agent works, and the task is not finished ([E-106](../KONZEPT.md#e-106)).
  Before, such a task showed `done/idle`, `done/pull_*` or `needs_decision/merge`.
- The one derivation (`agent_hub.attention.derive`) gives it a reason of its own in the category `blocked`: `wake_pending`, with the main session as reference and the end of the step as `since`.
  The ping stores that end (`step_ended_at`), so it stays the same when the hub finds the end late or the next main session takes the ping over; of several open wakes the oldest end counts.
- While the device of the main session is offline or retired the reason is `wake_unknown`: whether the agent works is unknown, and it is never shown as working.
  The record follows the event of the device, not a timer.
- Both have the state word `paused`; the page, the lists, the counters, the command line with `task wait` and `diagnose`, and the Agent API read the stored record.
- Neither notifies a person or wakes a hosted orchestrator, since the wait ends by itself; `wake_undelivered` follows only after the hub gave up.
- A task is not closed as finished during that wait, and the hub's supervision waits for its end.
- The ping is written before the record is derived, so no record in between calls the task finished.

## Consequences

- A restart of the hub or of the runner loses no wake: the row is in the database of the hub, and the device finds it again until it acknowledged it.
- Nothing is sent to a session whose step runs.
- There is no feature switch, no runner version the hub requires, and only additive changes of the contracts (`contracts/changes/STEP-WAKE.md`).
- The hub's supervision ([ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md)) acts on a task with `blocked/wake_undelivered` as it did when such a task showed `done/idle` (`agent_hub.supervision.rules.QUIET`).
  A given-up wake does not prove that the device is gone: an online session may not have taken it, and a device that was offline may be back.
  This adds no endless waking: ADR-1490 gives one wake per set of unfinished heads and at most two per input of a person, and a wake that is not taken is escalated once.
  The task keeps showing `blocked/wake_undelivered` as section 4 says, also after the turn of such a wake.

## Bounds

- The end of an operation adds one read by primary keys and by the task's sessions, and at most one insert and one audit row.
- A new main session takes over all open wakes of its task with one update, one insert and one append to the audit chain, however many there are.
  Both are measured at volume (`tests/platform/hub/operations/test_step_wake_timing.py`).
- The job runs every 30 seconds with two statements: the due pings by the partial index `session_ping_due`, and the subagents with a transition since its last pass by `session_child_active`.
  The second also reads the main sessions that came to rest since then by `session_main_rested`, and whether a ping of an end exists by `session_ping_subagent`.
  Both run without a lock; it takes the audit lock only when it found one, for at most ten pings and ten subagents.
  The search with a fresh cursor and with one twelve hours old, and the lookups of the record below, are measured at volume (`tests/platform/hub/operations/test_step_wake_search_timing.py`; the works `step_wake.missed` and `step_wake.attention` of the list of the response times).
  Beside them it reads and writes the one row of `step_wake_cursor` by its primary key.
  Before it gives a ping up it reads the turns of that session by `session_transition_working` and at most the 1,000 newest reads of that step by `audit_org_target_action_newest`, a figure of the work `step_wake.missed` as well.
- A reported read of the result of an operation or a subagent adds one lookup without a lock, by `session_ping_ref_undelivered` and, for a ping it finds, the newest turn of its session, a figure of the same work; only when it finds a ping does the push write it.
  An acknowledged wake adds one update by primary keys.
- A wake that nobody takes ends with its stored reason after 22 minutes on an online device, after an hour on one that is offline, and within 90 minutes on one that comes back in between, each plus one look of at most two minutes and one pass.
  Where a turn of the platform began and no read followed, the second ping takes that time once more.
  While the session holds its prompts on purpose the wait has no bound of its own: the task shows that reason instead.
- A step that ended costs at most one model turn more: a repeated attempt carries the same ping, the ends that wait together go out with one prompt, and a working session gets no prompt.
  Only a real result after the hub's expiry, or the second ping of section 4 after a turn nobody can tell the cause of, can cost a second one.
- The device state reads the page of pings in one statement and sends at most 1,000; the statement counts no backlog and runs once per request.
  It asks an index once per session of the device that has not ended, and three times more for each with a waiting ping.
  Then it reads single pings, each by its index: at most 1,001 for each of the three parts of the front (wakes, whiteboard pings, and those nobody takes now), and for the last quarter the 251 it needs, those of the front it comes past and one more per session.
  So a larger backlog of the same sessions reads no more rows, also when all its pings have the same time and when it belongs to one session beside many others.
- This holds whatever the statistics of the table say, because each of these reads can use one index alone.
  `session_ping_open` and `session_ping_open_kind` each begin with the session as an expression of their own, and a read names only the expression of its index.
  With the plain column in both, PostgreSQL 16 took `session_ping_open_kind` for the last quarter beside 500 sessions with a few pings each: it read and sorted all 10,000 pings of a session for each single one.
  The page is measured with a large backlog of every kind and with successors after `runner_not_updated` (`tests/platform/hub/sessions/test_device_state_timing.py`).
  Its rows are counted in `tests/platform/hub/notifications/test_ping_turns.py`, for one session alone and for one beside 500 others, with one plan for all values and with one for these.
- While a page leaves pings out, each of them is on a page before the round after the one it arrived in ends, whatever arrives, is delivered, held or released.
  A round over n waiting pings has at most one turn per 250 of them, and a turn ends with the first read after 90 seconds (the first one of a round after 90 or 180 seconds).
  With a read every 30 seconds two rounds so take at most 11 minutes with 500 pings, 47 minutes with 2,750 and 95 minutes with 5,750.
  A device that reads at most once in 180 seconds gets another turn with every read, so its bound is the same number of turns, each as long as the distance between two reads.
  One that reads every 90 to 180 seconds can get the first turn of a round, which may last 180 seconds, with two reads, so its bound is up to one read more per round.
  In applied pages the bound holds while the runner applies a page of every turn (section 4).
  A ping whose session moves to another device begins there as one that arrived.
- The record reads two more lookups per refresh, by `session_ping_undelivered` and by the primary key of the device.
- An offline or returning device adds the tasks with an open wake on it to those whose record follows, read by `session_ping_due`.
- The search for lost operations reads the partial index `operation_executing`.
- A runner wakes a session for a ping for one hour after it stored it; after that the session sees the ping with its next prompt, and the task shows the reason of the hub meanwhile.

## Rollout

- The migrations add columns, indexes and one table, which the hub before this change neither reads nor writes, and one of them makes old wakes due again (below).
- Steps that ended before the deployment are not told afterwards, except the turns of subagents within the last hour.
- The amendment of 2026-12-31 (delivery only by acknowledgement, the stored end of the step and the stored cursor) adds one column and one table of one row at the hub (`20270101012500_step_wake_ends`) and two columns at the runner (`20261231233501_ping_hub_id`).
  A ping written before it has no stored end and counts from when it was written.
  Hub and runner may be deployed in either order.
- A hub of before that amendment took any turn for the proof of a delivery and dropped the wake, so the task sleeps on: nothing is due, listed or taken over.
  The migration `20270101164500_step_wake_asleep` makes such a wake of the newest main session of an open task due again, unless the session began a turn since.
  It also lets the job decide anew on each wake given up although a turn of the platform began after it was written.
  Both are due 15 minutes after the migration, when no process of the version before runs any more, and go out with at most ten per pass.
  Such a wake is often older than an hour, so the hub gives it up at once when its device is away at that time; it is listed from then on (section 4).
  The migration `20270101202500_step_wake_given_up_listed` lists those a hub of before gave up without an attempt.
  One that such a hub still gives up while the deployment replaces it is shown and goes to the next main session, but is not listed for its own.
- A second ping an earlier hub ended as delivered because of a turn alone stays so: nothing stored tells it from a proved one.
- The amendment of 2027-01-01 (the fixed order of the last quarter) adds one table and two indexes at the hub (`20270101180000_device_ping_turn`, `20270101180100_session_ping_open`) and fills the end of the step in the undelivered pings of a closed step.
  The hub before it reads neither; such a ping it writes during the deployment counts as a whiteboard ping.
  The contract and the runner are unchanged.
