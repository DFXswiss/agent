# ADR-3486: Every pull request of a task is driven in parallel and by its own facts

Status: Accepted (2026-12-27).
Amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (sections 3 and 5 and the addenda "Every open pull request", "The hand-back", "An early stop no job continues", "The hub leads every pull request" and "Work for another pull request holds no job").

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: In the working mode `coordinator` a finished head gets its Review 1 job at once, and the jobs of a task's open pull requests are given side by side, in one prompt.
  Work of the task for another pull request holds neither.

(Numbered after its pull request, `adr/README.md`.)

## Context

- While the hub leads, the first job of a head was `quick_checks` (lint, format and types in a test VM), and Review 1 came only after it.
  Both waited until the task's own work ended, at most `FIX_WAIT` (2 hours), and every new head started that wait again.
- Work the hub could tie to no pull request held each one: a finished head stood `work_running` behind a test run for another pull request of its task.
- A task had one job at a time, so a second finished head waited until the session's turn on the first had begun and ended.
- A job was listed only to a session whose turn had ended, so a long turn on one pull request held the jobs of all.
- In the mode a session starts no review by itself, so each of these waits was a wait of the review.

## Decision

All of it holds while the hub leads (`Facts.leads`); without that every decision is as before, except the bound of point 4 and the one prompt of point 5.

1. **Review 1 is the first job.**
   A finished head gets `review_1` in the same pass.
   The job `quick_checks` is gone: it was the one step that put a test VM before a review, and the light checks start from the clean Review 1 record anyway.
   One that was ordered before and reached no session is dropped, one that did counts as done.
2. **A head is finished when its author stopped writing it.**
   The author is the task's main session while its turn is on this pull request, or a subagent that wrote it.
   It has finished the head when its turn ended, when it only waits for a `test.run` or a `github.get_checks` that it started after the push (`store.CHECK_WAITS`), or when it pushed nothing for one hour (`machine.AUTHOR_WAIT`, the time [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) leaves between two orders of a head).
   The main session has also finished it ten minutes after the head came and after its newest operation that writes a head (`machine.OWN_TURN_WAIT`, `store.AUTHOR_WRITES`: a commit, a base merge, a rebase or a push; amended on 2026-12-31).
   Its turn alone says nothing, because it may go on in it with other work, and a commit is the only sign of work on the head the hub sees.
   While a subagent that is no review and pushed nothing yet runs, that turn keeps the hour (`Facts.building`), since the subagent may build this head and only its push would tell; the ten minutes also count from its end.
   Ten minutes are shorter than the 15 after the push, after which the session may start Review 1 itself (point 10), so the hub's job comes first.
   A subagent keeps the hour: its turn is on its one pull request.
   Only the author's own wait counts: another session that waits for the checks of the same head says nothing about the one that writes it.
   The bound exists because a turn can go on for hours after the last push; a review of a head that then moves costs one review run.
3. **Work belongs to one pull request or to none.**
   An operation or a subagent belongs to the pull request its session wrote or got a job of last (`store.Touches`).
   Two jobs given within `DELIVERY_BOUND` of each other name none of the two, because what the session starts then may be for either.
   A job handed into a turn on other work does not turn the session to its pull request (`Order.mid`).
   The hub also knows it when that turn is over by the time it learns of the delivery, from the session's transitions (`store._into_turn`).
   What belongs to none never holds the first job of a head, except a review the session just started itself (point 10).
   It only keeps a job a session already has from being judged ended or left, so nothing is started twice; the bounds of those jobs (`REVIEW_WAIT`, `CHECKS_WAIT`) end that.
4. **One job per pull request at a time, not per task.**
   `store._one_job` keeps the rule that a delivered job whose turn may still run is not replaced.
   One job still waits for the other pull requests of the task: `hand_back`, whose session then runs a whole process inside its turn.
   It comes once none of them holds an undelivered job or one whose turn has not begun; its wait is the reason `other_job`.
   A job for the rows of the heavy runs that stale facts hide ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9) is the exception: it is handed over in no turn, so `hand_back` does not wait for it (amended on 2026-12-31).
5. **All jobs that are due reach the session in one prompt, also while it works.**
   A second prompt would end the turn of the first, so the jobs of one session are one prompt (`texts.prompt`), named by its oldest job.
   A session in a turn gets them as every other instruction: the guest tells it that one waits.
   A job that writes the head waits while the session's own turn is on that pull request (`Order.parked`), since two would write one branch; a review does not.
   It also waits while that turn began with several jobs, one of them of this pull request, since the hub cannot tell which one the turn is on (`Facts.mixed`).
   The state of the pull request keeps which job began the turn until a pass sees the session at rest (`State.taken`), so the wait outlasts the job another one took the place of.
   In a prompt with several jobs, or one that interrupts work, no job asks to end the turn (`texts.END_BESIDE`).
6. **The main session hands over, subagents work.**
   With several open pull requests the main session requests the review subagents itself, does the merge of a job `conflict` itself, because that starts at once ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), amendment of 2026-12-27), and gives every other job to a subagent of its pull request.
   One that already works on that pull request gets it, so two never write one branch.
   So its turn is short, and no pull request waits for another one's fix.
   The rule stands in the prompt (`texts.PARALLEL`) and in the topic `mode-coordinator`.
7. **One test run of the task at a time stays**, over all its subagents, as the rules for test VMs ask.
   Review 1 waits for none, and no review job does: Review 2 falls due only after the rows of the heavy runs the change touches ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).

8. **A job nobody works on comes again beside the others.**
   The repeat of [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md) waits for no job of another pull request any more, only for work that may be for it.
   The turn of the main session counts as such work, while it runs and 15 minutes after it, for each of the newest jobs given within `DELIVERY_BOUND` of each other.

9. **A session that ends counts for every job of the task.**
   A started session gets the jobs of all pull requests, so the wait before the next start ([ADR-3370](3370-a-job-no-session-takes-starts-a-session.md)) is the longest one of the jobs no session took (`store._one_wake`).
   Each of those jobs keeps the start (`store._shared`), so the wait stays when the pull request the session was started for is closed; the audit names the start once.
   A job ordered after that end waits only its own, so a new conflict is not held by the failed starts of another job.

10. **A session goes on itself when the hub orders nothing** (added on 2026-12-31).
    A session whose finished head got no job for a review within 15 minutes (`DELIVERY_BOUND`) after that review fell due may start it itself, once (topic `mode-coordinator`).
    Review 1 falls due with the push of the finished head.
    Review 2 falls due at the head whose Review 1 has no defect once all its light checks are green and, where the change touches a heavy run, its rows are there and `heavy test rows` is green ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)); the 15 minutes count from the last of these, so the hub's job comes first there too.
    A review that carries over to the head never falls due: a head that only adds rows or other CSV files, or only takes the base in, keeps its reviews ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md), [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
    The session starts none there, also not after the 15 minutes: where the carry is not proved, the hub orders the review.
    A verdict in `github.list_reviews` names its head and its time but no run, so the session takes any verdict of the head given since the review fell due as the result of that run.
    That holds because Review 2 falls due only after the verdict of Review 1.
    The hub knows such a review from its creation: a subagent with the profile `review` that no job asked for (`store.Touches.own_review`), created since the newest push to the pull request.
    It holds the first job of a run, and a review job no session got yet is withdrawn (`machine._beside`), so no second review starts when both act at the same moment.
    Two cases are left out of the withdrawal.
    The first is a review started after two jobs of different pull requests that came within 15 minutes of each other, with no push and no further job in between.
    The hub cannot tell whether it answers one of those jobs (point 3), so it does not count as the session's own: it holds a first job only once it read the pull request, and it withdraws none.
    The second is the next review the session starts after a review that was already running answered a job, with no push and no further job in between.
    The hub ties a job to the first review that starts after it, so it counts this one as asked for by that job, for the pull request of that job: it withdraws none and never holds a job of another pull request.
    In both cases the job stays and reaches the session, and its text says what the running review means for it, as for a job the session got in that moment (below).
    A subagent that a review starts for itself is a part of that review and no review of its own (`store.Subagent.lane`).
    The hub knows no run of a review, but Review 2 starts only after the result of Review 1, so an older review holds and withdraws no Review 2 (`machine._of_run`), also when it read the pull request and its subagent still runs.
    A review job says that a review of the same run and head that still works is its answer, and that the job replaces only one that failed, stalled or began more than three and a half hours before the job (`texts.OWN_REVIEW`, `texts.REVIEW_HANGS`).
    Until such a review read a pull request it may be of any head of the task, so it holds each of them, for at most 15 minutes after its first turn (`store.Subagent.unread_until`).
    It cannot read one while it waits for a device, so it holds them then too and keeps its place in the queue, for at most four hours (`REVIEW_WAIT`) after its creation.
    Between the device and its first turn it holds them for 15 minutes after its newest change of state, never past those four hours.
    After that the hub orders its own review, whose text says that it replaces the one that waits.
    A review that works from a bundle and records no read of the pull request is not replaced for that: the job that comes after the 15 minutes is answered by it.
    One without a result holds the head for `REVIEW_WAIT` at most, then the hub orders its own, whose text says that it replaces the review that hangs.
    These four hours count from the start of that review and not from the start of the head's step (`machine._held_from`): from its creation, or from its first turn when it waited for a device.
    A Review 1 that runs on after its result also keeps no delivered Review 2 job waiting: when the subagent of Review 2 ended without a result, the job comes again after 15 minutes (`machine._run_ended`).

## Amendment of 2026-12-31: three waits instead of three useless jobs

Point 7 allows one test run of the task at a time, but every green head got the job for the rows of its heavy runs at once.
Their subagents then waited for hours or ran beside each other, and a job older than six hours came again beside its waiting subagent.
All of this holds while the hub leads.

1. **One pull request of a task runs its heavy runs at a time** (`agent_hub.coordinator.heavyqueue`).
   The job for the rows goes to the pull request nearest to its merge (`machine.distance`), then to the one that waits longest.
   The others wait in `checks` with the reason `heavy_queue` and their place, count no round, and no time of a job runs before its turn.
   A new head, another job of the pull request, its end, or a job nobody works on frees the turn in the same pass.
   A job that comes again because nobody worked on it stands behind the others.
   One no session can take now, because stale facts hide it or a turn on its pull request runs, keeps the turn for 15 minutes (`DELIVERY_BOUND`).
   A turn a session has is never taken away for a nearer pull request, and every other job stays parallel.
2. **Migrations that do not fit the base are repaired before the next review** (`machine.Facts.unfit`).
   Their job came only for a finished head, and its new head lost both reviews.
   It comes now before Review 1 or Review 2, whichever the head lacks, but not beside a fix, findings, a running review or an author who still writes.
   Migrations the hub could not read order nothing, and end no job for them that was given.
   A head with both reviews gets the job as before ([ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md)), and no review is carried over that was not before.
3. **A head whose every red check is red at the tip of its base as well waits with the reason `base_red`** (`agent_hub.coordinator.basered`).
   Such a check gave one job `fix_checks` per pull request, although no branch but the one that repairs the base can end it.
   The hub compares the rows GitHub's events brought it, and asks GitHub nothing.
   A check the base never had a result of is no reason to begin the wait.
   While a new tip has no result yet, the last one the hub knew counts (`machine.State.base_names`), also while Review 1 or a job runs.
   Review 1 of the head and the fix of its findings go on, and that fix is not replaced while somebody works on it, whatever becomes of the base meanwhile.
   Once the check is green at the base the job `fix_checks` comes, whose first step takes the base in.
   The waits last at most six hours (`CHECKS_WAIT`) together per head: the pull request that repairs the base may have the same red check for a cause of its own.
   A wait that ended and begins again on the same head goes on with the time already used (`machine.State.base_used`).
4. **The list of open pull requests names both waits to every client.**
   It sends each as the step `unknown` with the hub's word, as every step added since [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) (`agent_hub.pulls.every.LATER_STEPS`), and the page reads the word.
   A page loaded before the deployment shows an unknown step instead of refusing the list, so the request needs no new form.

How these waits stand to the bounds of the turns and of the rounds is decided in [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) (point 9).
## Consequences

- A lint, format or type error is found by the light checks after Review 1 and costs a new head with a new Review 1.
  That is the price of a review that waits for no VM; the harness still asks for the checks before the push.
- A review may start on a head its author pushes over later in the same turn; the machine then starts the head's steps again as for every new head.
- The audit and the merge conditions keep the values `quick_checks` and `quick_running` for older rows.
- A runner hands no prompt with a job of an earlier prompt whose delivery the hub has not taken yet; it waits for that report and the listing after it (`agent_runner.notices.delivery._overlaps`).
- The guest changes in one point only (the attempt of a registration, below): a runner reports `covers` as it was listed, and after a repeated hand-over exactly the jobs the prompt held, so a job that came later is listed again.
  Since #4699 the runner keeps that list with the prompt before the guest gets it (`agent_runner.notices.delivery.taken`), so a restart between the hand-over and its report hands no job a second time.
  While such a prompt is registered and neither accepted nor refused, a prompt with another ID that holds one of its jobs waits (`agent_runner.notices.delivery.pending`).
  The acceptance or refusal wakes the fetch as soon as the runner stored it (`agent_runner.notices.session_state`), so the job waits for no tick.
  The guest can lose a registered prompt without a word, as at a suspension, so that wait ends after 15 minutes of rest of the session (`PENDING_S`), added up over its turns, and the job is handed again.
  The runner cannot tell a lost prompt from an acceptance it could not read for that long because the link to the guest was down, so the session can then get the job twice.
  An older runner reports the prompt's `id` alone then, and its further jobs are handed again.
  The wait ends to the second: the fetch sleeps no longer than to the end of the first such wait (`agent_runner.notices.delivery._pause`).
  A wait that ends while the fetch that left its job still runs is followed by another fetch at once.
  The wait starts anew once the prompt goes to the guest again, also when storing the guest's answer fails afterwards.
  A session that begins to rest while a job waits wakes the fetch, so a rest shorter than the tick is not missed.
  The rest counted so far changes only with a committed transaction of the journal (`agent_runner.sessions.consume.VmJournal.after_commit`).
  The jobs are found by the job and not by the session (index `platform_prompt_jobs`), so a session with a long history costs no more.
- A refusal belongs to one registration (guest change `COORDINATOR-ATTEMPT`, added on 2027-01-01).
  The runner can read the refusal of an earlier registration after it registered the same prompt again; counted for the prompt, it released jobs the guest holds, and a second prompt brought them twice.
  Each registration therefore carries an attempt that the guest names in its refusal, and only the refusal of the newest one releases the jobs.
  Once the refusal of a bound attempt was read, the guest holds nothing of the prompt, so all jobs of its next registration are kept until the answer, also a new one, and none waits when the guest refuses that one itself.
  A refusal read while no attempt was bound does not prove that: a runner from before the attempts may have registered the prompt several times, and the guest may hold a later registration than the one it refused.
  Only the jobs both lists name are then kept until the answer, so a job the guest never got is not reported as delivered.
  When that answer is `id_conflict`, the guest does hold another registration, and with `state_conflict` it may have accepted one whose acceptance the runner has not read (added on 2027-01-02).
  No refusal that names no attempt counts then, whether the runner read it before the registration, while that was under way or later, because nothing tells which registration it was of.
  The jobs wait for the acceptance or for the 15 minutes of rest, so no job waits for ever.
  The price is that they also wait those 15 minutes when the refusal was of the registration the guest held, or when the session was not active and the guest holds nothing.
  Limit: when an older runner left several refusals unread and an older guest takes the next registration, the second of them still releases its jobs, so the session can do one twice.
  Limit: when that answer is lost, a new job of the next registration is handed again under its own ID, so the session can do it twice; with a guest that names no attempt this can happen after every refusal of a first registration.
  Limit: when the hub lists a job of such a prompt under another ID before the runner registered the prompt again, a refusal that names no attempt still releases its jobs.
  The guest may hold a later registration than the one it refused, so the session can do such a job twice.
  Limit: when an older guest's answer to the repeated registration is lost, a further refusal without an attempt that is read afterwards releases the jobs too, because only that answer would have bound an attempt.
  While a repeated registration waits for its answer, the refusal of the one before it is kept; when the guest does not take the repeated one, that refusal counts again and the jobs are handed at once, except in the case above.
  It counts only when the journal's transaction that read it was committed: the refusal writes the prompt's row without changing a value, and the runner compares the version of the row (`xmin`) under its lock.
  The journal marked no refusal in that row and so sent no notification; the runner wakes the fetch itself once the refusal is stored (`agent_runner.notices.delivery._store_answers`).
  It is kept in the runner's memory (`agent_runner.credentials.acting.RETRIES`): after a restart in that moment, or when two answers in a row were lost, the 15 minutes of rest hand the jobs.
  A guest without the change names none: after a second registration whose predecessor was not seen refused, no refusal releases the jobs, so they wait for the acceptance or for the 15 minutes of rest.
  The place in the guest's journal is no substitute for the attempt, because the guest can refuse the earlier registration between the runner's look at the journal and the new registration.
- The same prompt can be registered again with another list, when the answer to its first registration was lost.
  The guest never replaces a registered text, so its answer tells which one it holds, and the runner keeps the jobs of that text (`agent_runner.notices.delivery._keeping`).
  With `2xx` it holds the new text; with `id_conflict` it still holds the earlier one.
  Of a prompt an older runner stored without a list only the job that names it was surely in it, so only that one is kept until the guest takes the new text.
- When the session took only some jobs of a listed prompt before, the runner reports those and fetches again at once for the others (`agent_runner.notices.delivery._follow`), once per report.
  Such a report is sent at most once per fetch, and never before the hub's `Retry-After` has passed, however often something else wakes the fetch.
- Limit: while no such answer tells it - the one to the repeated registration is lost as well, or is `state_conflict` - the runner keeps only the jobs both lists name.
  A job only one of them names is then handed again, so the session can do it twice; to report it could lose a job the session never got.
- When storing the guest's answer to the repeated registration fails, the runner keeps the answer in its memory and stores it before it hands anything else (`agent_runner.notices.delivery._store_answers`, added on 2027-01-01).
  That holds for `2xx` and for a refusal, and also when the store could not be reached at all.
  Only a restart of the runner in between leaves the jobs both lists name, as in the limit above.
- Limit: when the answers to two registrations of a prompt are lost and the third is answered `id_conflict`, the guest holds the first text with the first attempt, while the runner keeps the second attempt bound.
  The guest's refusal then names an attempt the runner does not wait for and releases no job.
  Jobs listed under another ID by then wait for the acceptance or for the 15 minutes of rest.
  That is accepted: the jobs come late, but none is lost, and to count the refusal of any attempt would hand jobs twice.
- A new job in one prompt with a job that waits for an earlier prompt waits with it, without a limit of its own while the session works.
  The hub writes one text for all jobs of a session and the device writes none ([KONZEPT E-88](../KONZEPT.md#e-88)), so the device cannot hand the new job alone, and the whole text would bring the held job twice.
  A prompt per job is rejected below; the earlier prompt already waits at the guest for the end of the same turn, so the new job loses the time until that prompt is accepted, refused or lost.

- No job ends the instruction of a person: when the session then stops early and no job runs, the early-stop check continues it (`earlystop.store.handed_job`).
- Jobs that do not fit one prompt (`texts.TEXT_MAX`) are several, and the later one says that the work before it goes on.
  A single job that leaves no room for what the prompt adds goes without it.
- A job handed into a turn makes the session end that turn and begin another one.
  A pass between the two sees the session at rest, so a head it was still writing can get its Review 1 early; that costs one review run.

## Rejected

- A main session per pull request: a task has one main session, and its rights, chat and budget hang on it.
- One prompt per job: the second ends the turn of the first early, which is why the jobs were given one after another.
  Only a job that becomes due after a prompt went out is a further prompt, and it says that the work before it goes on.
- A shorter bound instead of the author's facts: it would review half-written heads and still make finished ones wait.
