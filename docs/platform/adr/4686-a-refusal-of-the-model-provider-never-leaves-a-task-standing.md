# ADR-4686: A refusal of the model provider never leaves a task standing

Status: Proposed (2026-12-31).
Amends [ADR-4581](4581-a-task-works-while-anything-of-it-works.md) (section 2: the category of the two records of a refused turn; section 3: the hub continues a refused turn that no runner continues) and [ADR-076](076-situation-view-and-attention-categories.md) (the same two records).
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): section 3 and the bounds: a subagent that waits for its next try no longer rests after 7 of the 8 hours of its unit.
Its wait becomes an end with an archive, and the hub orders the continuation, which starts a successor (step 9 of ADR-5806); the schedule of section 1 stays.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76) (a device decides nothing), [E-66](../KONZEPT.md#e-66) (the hub deletes nothing), [E-89](../KONZEPT.md#e-89) (the runner version), [E-106](../KONZEPT.md#e-106) (a wait is never presented as work)
- Deviates from DESIGN.md: no
- Summary: The hub decides when and how often a turn the model provider refused is continued, and spreads the continuations so that many tasks do not start at the same moment.
  The runner carries the schedule out, and the hub continues itself every main session that no runner continues.
  A refused login gives one notification to the person who can renew it, and the tasks that wait for it go on once it is renewed.
  A subagent whose login was refused keeps its turn and the instructions behind it until then.
  A task that waits for its next try is shown and counted as a wait, never as work.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A refusal of the provider (HTTP 429, an overload, a server error) reaches all sessions of an account at the same moment.
  Without a spread their continuations also start at the same moment and are refused together again.
- An overload or a server error can last longer than the 13 minutes three attempts cover.
- The runner's note of a refused turn lives on one device; without it nothing continues the turn.
- No wait helps a turn whose login the provider refused: it needs a renewed login or another access.
- One refused login stops every task that uses it, and a notification per task says the same thing many times.
- A refused login ended the instruction of a subagent at once.
  The next queued instruction was handed over, refused as well and lost, and the last refusal failed the subagent with `agent_exited` (two subagents on 2026-12-31, 12:04 to 12:05 UTC).
  Their main session went on two minutes later, because only a main session is continued after a renewal of its login (`agent_runner.model.revocation`).
- The platform's own prompts (the wake of a finished subagent, a notice, the driver of a working mode) went to a session whose continuation was still due.
  Each started a turn the provider refused again, and each set the count of the attempts back to the start.
- The record of a due continuation was of the category `working`, so a task in which nothing ran was counted as running.

## Decision

### 1. One schedule, decided by the hub

- `agent_hub.models.refusals` names per attempt the wait after the refusal and the seconds the sessions are spread over: 10 to 70 seconds, 3 to 6 minutes, 10 to 20 minutes, then every 15 to 30 minutes.
- A session's place in the spread follows from its ID and the time of the refusal, so it is the same after a restart.
- The spread is added after the latest of the wait, the provider's `Retry-After` and the end the access order names.
- The platform goes on for 8 days after a rate limit, the longest limit of a subscription, and for 1 day after an overload or a server error.
- Each class is judged by its own refusals that no other class interrupts, so one overload after days of a rate limit is the first of its class.
  A refused login of a subagent is judged by all of its refusals until its turn ends normally: another error between them gives none of them back.
  All refusals of a chain together end after 8 days, so classes that take turns do not go on without end.
  The wait before the next try follows the whole chain and does not start at the shortest one again when the class changes; only a refused login of a subagent follows its own count (section 3).
- The number of tries alone does not hold these bounds, because a provider may name a longer wait for each.
  The runner therefore stores the end of the class and of the chain with the refusal that begins them (`model_fallback.retry.within_s`, `runner.turn_retry`), so a restart moves none.
  Neither a wait nor the provider's `Retry-After` puts a try behind such an end: the last try starts there, and its refusal ends the continuations.
  The end an access order names is the hub's own and is followed past it.
  Towards a hub that sends no `within_s` the number alone bounds them, as before.
- A continued turn that ran 15 minutes had answers again: the next refusal starts the count and the times anew.
- After a rate limit the sessions of a device on one access share one answer instead of asking one by one.
  One continuation is waited for 60 seconds, a refusal holds the others for 5 minutes, the time a rate limit defers an access for new placements, and one that goes on frees them, spread over a minute.
  A refusal holds a session at most 15 minutes past its own time, and a person's prompt is never held.
- The main sessions whose wait for an access ended at the same moment follow the same rule.
- The device state carries the schedule (`model_fallback.retry`, `api` 6), and `agent_runner.model.retry` follows it for main sessions and subagents.
- While a continuation is due, every other prompt of the platform waits behind it (`agent_runner.prompts.queue.continuation_due`); a person's prompt never waits.
- A prompt of the platform that starts a turn all the same keeps the count, so its refusal waits on at the place the schedule had reached.
  A person's prompt and the end of a credit or model pause start the count anew.
- The hub's wake for the end of a step ([ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md)) waits behind it as well: no attempt of it counts while the time of the continuation is ahead (`agent_hub.notifications.steps`).

### 2. The hub continues what no runner continues

- The job `models.refusal_wake` (`agent_hub.sessions.model_wake`, every 15 seconds) reads the `idle` tasks whose reason is a rate limit, an overload or a server error.
  It also reads the `pending` tasks with the reason `model_retry`, the form of such a task while a continuation is due ([ADR-4759](4759-a-wait-has-a-state-of-its-own.md) section 5).
  With no such task and none due, a pass is two reads of partial indexes and no write.
- It continues the newest main session once 30 seconds passed after the stop and after the time the runner named.
- It leaves out a session that waits for an access, that the urgency rule holds, or that a person stopped or interrupted.
- It needs no working mode and no setting of the workgroup, and it leaves a task in the working mode `coordinator` to its mode.
- It never starts a continuation before the known end of a limit of the session's access, also when that limit is seen only once the continuation is due.
- Of several sessions on one access the device gets one continuation per listing.
  The listing reads on past the held ones until it has as many free ones as the device asked for, so a blocked access never hides the continuations behind its own.
- The refusals since the last answered turn or the last turn a person started are one chain, and its length is the attempt of the schedule.
  The `idle` a session reports after a pause, once its agent is ready again, ends no chain.
  The chain is read as far back as its longest bound of 8 days, in pages and without a limit of their number: a session that pauses in every wait writes five transitions per try, and a chain cut short would never reach its bound.
- The first continuation of the hub waits as the third of the runner, which had its tries before.
- Each stop is decided once: a row `planned` or `exhausted` in the append-only table `hub.model_wake`, unique per stop.
- `exhausted` ends the chain at its bound: the task keeps the class of the refusal as its reason and the attention record `needs_decision/model_refused`.
- Every step is audited as `session.model_wake` with its reason.
- The continuation reaches the device as a notice of the kind `supervision`, which an older runner hands as well; a second report of its delivery writes nothing.

### 3. A refused login

- The session goes on once its access may work again: the hub ordered another access after the stop, the login of the access was written after it, or a reading or an answered request ended a `blocked` limit of it after it, and no `blocked` limit holds it.
- A write of the record that keeps the login is no renewal: a new name, a new key of its envelope or a transfer.
  The record keeps the time its login was written beside the time of its last write (`login_at`, `login_kept_version` of `hub.credential`, `agent_hub.credentials.records.LOGIN_AT`).
  A new order for the record the provider refused is no renewal either.
  A renewal an older runner stores without naming it as one keeps the time of the login too, because the hub cannot tell it from such a write; then a reading or an answered request shows that the login works.
  It shows that also when the `blocked` limit was made for an earlier version with the same login (`agent_hub.models.limits._SAME_LOGIN`).
  Where the limit ended with such a write, or stayed under the key of a former owner, its row is never changed again: the newest reading the hub keeps of the record shows it, when it is readable and from after the stop (`agent_hub.models.refused_login._read_at`).
  The time of a reading is never taken as later than the time the hub received it (`shown_at` of `hub.quota_snapshot` and `hub.subscription_quota`), because the clock of a device may run fast and date a reading from before the refusal after it.
  Of a reading the hub kept before it kept that time it is not known, so that one shows nothing; the next one does.
  No fact shows that a login works while any block of the login is confirmed or one is later than the fact: a reading, the end of a block by a reading or an answered request, or the write of the login (`agent_hub.models.limits.doubted`).
  So a session whose refusal a reading ended is not continued once a newer session confirmed that the provider refuses the login, also after a transfer that took both blocks along as ended ones.
  A block is confirmed by the time of the login and not by the version, for an own subscription and for one of an organization alike, so a write that keeps the login changes nothing of it.
  Once one is confirmed, no reading and no answered request ends a later block of that login either (`agent_hub.models.limits._CONFIRMED`).
  Every block belongs to one record, and only the blocks of a record prove something of its login (`agent_hub.models.limits.OF_RECORD`).
  The key of an own subscription names its owner, so a block under it names the record it was made for in `identity` of `hub.access_limit`.
  A block of another record of that owner, one that was marked before or that moved away, confirms nothing of the marked one.
  When a record changes its access key with a transfer or another use, its newest confirmed block, the end that one followed and its newest end by a reading go along as ended blocks (`agent_hub.models.limits._follow`).
  So a login the provider really refuses stays refused after a move, and a single refusal ends with the next reading there too.
  Blocks of own subscriptions from before 2027-01-01 name no record and are not assigned one afterwards, because the hub cannot tell reliably which it was.
  Such a block holds on, proves nothing, and ends with the next readable reading or with the next stored record, also when it was confirmed before.
  A login that is really refused then costs one more round until a block that names it is confirmed.
  After an unnamed renewal of an older runner a confirmed block therefore counts on until a renewal that is named, or a new login.
  The refused login is the one of the record the session ran on at the stop.
  For an own subscription or API key that is the record its owner had marked then, also when it was removed or moved since (`agent_hub.models.refused_login.record_of`).
  What the move did not name, the mark and the kind, is read from the next kept row of the record.
- The rules that choose an access stay those of `agent_hub.models.access`.
- The notification worker looks at the waiting tasks after the changes of accesses, so a renewed login continues them without waiting for a job.
  It looks after the decisions that waited at the change, because a look before them would read the former orders, and once for all changes until then.
  Decisions that arrive later never put the look off, however many keep coming; a change behind them gets a look of its own after them.
  When the job `models.access_pending` leaves the rest of a decision to the worker, it gives the signal of a change again, so a look comes after that rest as well.
  The job `models.refused_logins` (every 300 seconds) is the safety net, and both go round the same tasks page by page (Bounds).
  Every change makes its first pass itself, whatever the job does at that moment.
  A change stays noted until the first page of a circle that began after it was looked at without a failure.
- The hub continues such a session 330 seconds after the stop at the earliest, because the runner tries a renewed login itself within 300 seconds.
- The person who can renew the login gets one notification `subscription.attention` with the cause `provider_refused`, however many tasks wait for it: the owner of the subscription, or the admins of the organization that owns it.
- The notification goes out when the hub counts the refused record as `blocked`, or with the first look of the job 330 seconds after the stop when the login is still the refused one.
  A block of the record that took its place under the key of its former owner says nothing of it (`agent_hub.models.limits.blocks_record`).
- None is written while one was written since the login became usable last: since it was stored, or since a reading or an answered request showed that it works.
  Such a reading also closes the notice of a person who transferred the subscription since, because only its new owner can renew it.
- Once the login works again its unread notification is marked read, after every change of an access and with the job.
  It stays open while a later refusal puts in doubt that the login works.
  An open page hears it at once: the same frame that brought the notification comes again with `read_at`, after the commit, and the page takes it out of its count.
  A later refusal of that login gives one new notification, and an unread one of the former login does not hold it back.
- An access without a subscription record, such as an API key, gives one notification per workgroup to the owner of the task.
- A subagent whose login was refused keeps the turn of its instruction, so the instructions behind it stay in the queue and nothing fails it.
  One mechanism of the runner does it, the one that already bridges a renewal that revokes the former access token (`agent_runner.model.retry`, `LOGIN_REFUSED`): the waits the hub orders with a count of the class's own (`login_attempts`), and never before the end the access order names.
  A login refused before the first device state is decided once that state names the order.
  This decision extends it in two points, both ordered by the schedule of section 1, which then takes the place of `model_fallback.child_login`: the schedule goes on every 15 to 30 minutes at the cost of one refused request each, and the turn starts already 10 to 70 seconds after the gateway of the session got another credential.
  The hub's count for the class `authentication_failed` bounds it at 8 days; then the turn ends and the subagent fails as before.
  The hub gets no time for such a turn, because it waits for the person who can sign in.
  The provider's `Retry-After` does not hold it either, because it says nothing about the sign-in.
  Towards a hub that sends no schedule the mechanism is unchanged: the waits of `model_fallback.child_login`, never before the provider's `Retry-After` while the order of the refusal holds, whose times the hub gets, and without that order the turn ends.
  The hub still sends `child_login` for the runners that do not know the schedule.
- The unit of a subagent runs 8 hours at most, and its end would lose the turn and the queued instructions.
  A subagent that waits for its next try is therefore suspended after 7 of these hours and resumed in a new unit once the try is due (`agent_runner.subagents.turns.Turns.rest_waiting`, `wake_child`).
  It is not resumed while its access order waits or names no access, because the resume would fail it.
  (Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) these two sentences are replaced for the target design.
  The waiting subagent is ended with its archive at the hub, neither its turn nor the instructions behind it are lost, and the hub orders the continuation once the try is due.
- A running subagent that nothing serves gets an order that waits, looked at again every 15 minutes, instead of an order without an access, on which its runner would end it (`agent_hub.models.access._awaits_login`).
  That is so when a released subscription or the owner's own one needs a login or was refused, and when the credential it ran on last was deleted.
  The order carries the reason `model_access_unavailable`, because no quota is used up.
  A subscription that is still stored but no longer released is no such case: a person ended its use.
- A deleted credential leaves the gateway of a subagent at once, as before.
  A subagent whose refused turn is still continued is not ended for it: nothing runs that needs an access.
  Its runner continues nothing while the gateway is empty, delivers the access of a later order in place, and then continues the turn before the instructions behind it (`agent_runner.model.gateways._rests`, `agent_runner.model.retry._emptied`).
  An instruction to a suspended subagent whose order waits without an access waits too.
- The refusal of a subagent's login tells the person at once (`session.login_refused`, `agent_hub.sessions.model_wake.tell_child`), because its task may go on working and then no job finds it standing still.
  The signal carries the time of the stop, so a worker that runs late still tells the owner of the refused login, not the one of an order that replaced it meanwhile.

### 4. A wait for the provider is not work

- The hub derives and stores one record, and the page, the CLI and the API read it (`agent_hub.attention.derive`, `agent_hub.attention.store`).
- While a continuation is due and nothing else of the task works, the record is `blocked/model_retry` with `wait_until` and `since`, the time of the stop: state word `paused`, overview `no_agent`.
  It is no occasion for a notification or for an event of the orchestrator, because nobody has to do anything: it is one of the waits that end by themselves, like the wait for the wake of an agent (`agent_hub.attention.derive.QUIET_WAITS`).
- A due continuation that is held behind the answer of another session or behind a limit names a new time: the runner reports the end of its hold, and the hub writes the known end of the limit or its next look, for at most 15 minutes past the due time.
- For 60 seconds after its time a continuation counts as starting, and the hand-over and the end of an access wait keep that time, so the record does not turn into a wait for a person between the time and the turn.
- For 60 seconds after the refused login of a subagent the record is `blocked/model_retry` as well: the report of its runner is on its way.
- After these bounds nothing says that the turn goes on, for example because the device is silent, and nothing prolongs the time.
  When the hub knows that the device of the main session is silent, the record is `blocked/pulls_unheard` with the state word `unknown` and the beginning of the silence ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 10): after a rate limit, an overload or a server error its runner may be continuing the turn.
  The hub knows that only for a task with an open pull request whose notice the device did not take.
  Otherwise the record is `needs_decision/model_refused`; its text says that no continuation is known, not that there is none.
- A task in which another session or a machine works shows that work: one part in real work is enough.
- Once nothing continues the turn, the record is `needs_decision/model_refused`: state word `question`, situation `decision`, a wait for a person.
- When every pull request of a task ended, the hub does not book the task as completed while its record is `blocked/model_retry` or `needs_decision/model_refused`: the refused turn is not finished (`agent_hub.tasks.completion`).
- `stop.continues` of the CLI follows the reason of the record, not its category.
- `diagnose --task` names such a task `task_continues` or `task_needs_person` with the cause and the next step, never `task_running`.
  A refused turn whose record waits for a quota with a known end is `task_continues` with that time: it goes on by itself.
  So is one whose owner may choose another access before that end (`needs_decision/quota_choice`); a refusal for want of credit never is.
  While the computer the turn depends on is silent (`hub_next` `unknown`, `pulls_unheard`), nobody knows whether it goes on: `stop.continues` is null, `task wait` does not settle, and `diagnose` answers `task_unknown` or `pulls_unheard`.
  `diagnose`, `task show` and `task wait` read this from one function (`agent_platform.tasks.provider_stop`), also for a refused turn of a subagent that the task's own row does not name.
  The class of such a stop is that of the session whose continuation the task waits for; `stop.reason` is null when no session or more than one class comes into question.
- `get_subagent_result` answers `idle` with the cause and the beginning of the wait for a subagent whose refused turn is still continued.
  The next try it names is the one in force, the end of a hold included, on the same device as on another one; 60 seconds after it none is named.
- For a subagent on another device the hub names the wait to the parent's device from its own record (`remote_children[].wait`, `agent_hub.sessions.child_wait`).
  It hints that device to read its state when the turn is refused and when the access order begins or ends to name no access.
- A subagent on another device that rests with an open instruction and without a named wait is answered `unknown`, never `working`.
  That is so with an older hub, with an older runner of the subagent, and for the seconds an instruction or a result is still on its way.
- A pending `subagent.instruct` whose subagent stands still says so in `get_operation` (`waiting.reason` `subagent_waits`) with the same cause; for a subagent in `unknown` it stays a bare `pending`, which claims neither work nor a wait.
- The prompt that wakes a parent is sent only once a turn ended, so it never presents a wait as work.
- A subagent that waits for an access that does not exist is shown with that cause, not with its old refusal and a next try: the end of its order is only the time of the hub's next look.
  The hub writes the beginning of the wait into the order (`cause.since`), and the renewals of the order do not move it.
  While nothing of the task works and the subagent has something left to do, the record is `blocked/model_access_missing` with that beginning, and `get_subagent_result` names both.
  The runner reports no time for such a turn; it reports one again once an access serves.
- The owner of the task gets one notification `task.attention` per such wait, also while the main session works on (`agent_hub.notifications.rules.access_rule`).
- An operation `subagent.instruct` that waits behind a subagent standing still is no work (`agent_hub.sessions.derive.instruction_waits_sql`): it stays `executing`, but the task does not count as working for it.
  Its record is then what holds the subagent: `needs_decision/model_refused`, `blocked/model_access_missing`, or `blocked/quota_wait` until the used-up quota is free.
  Once the subagent takes the instruction, it counts as every running operation.
  Until then the hub does not book the task as completed (`agent_hub.tasks.completion`), and its supervision wakes nobody for it.

## Alternatives not taken

- Ending the refused subagent and starting a replacement: the replacement would have to get every queued instruction, and the context of the first one would be lost.
- A schedule in the runner: the retry policy is a decision, and a device decides nothing.
- A new kind of notice: an older runner would refuse it.
- A random spread: a restart would draw another time.

## Bounds

- The job reads at most 100 tasks per pass, the `idle` ones from the partial index `task_model_stopped` and the `pending` ones from `task_active`, and decides each stop in a transaction of its own.
- A look at the tasks that wait for a login takes 25 tasks per pass, each in transactions of its own, and goes on after a second or behind the decisions queued meanwhile until it saw all of them.
  A change of an access during that adds one more circle, however many changes come.
  A pass that fails or is stopped moves neither the position nor the note of a change.
  While a circle is open or a change is noted, the job repeats the failed pass after 1 second, and after twice as long with each further failure in a row, up to its interval.
  Of two passes from the same page the first one to end moves the position, so a late one neither skips a page of a newer circle nor opens a closed one.
  While a decision goes on in several pieces, the look waits for at most five more rounds of the queue (`agent_hub.notifications.signals.LAPS_MAX`); then it runs, and once more after the piece that still waits.
  A restart of the hub loses the position alone; the next pass begins anew and writes nothing twice.
- A session with a refused turn counts for its subscription after a further order for as long as the longest wait of the schedule, 30 minutes, and until 60 seconds after the time its continuation names (`agent_hub.models.assigned`).
- No step of the two jobs and of their event paths waits long for a lock (`agent_hub.jobs.turns`, [ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7).
  A step that finds a lock held longer is rolled back, the pass ends after three of them, and the job runs again after 1 to 8 seconds with that step first.
- The listing of the device's notices reads its live sessions by lookups per session, 500 due continuations per statement.
- A last try starts up to the spread of its attempt, at most 15 minutes, after the end of its class or chain.
- A runner before ADR-4581 reports no reason for the stop, so the hub cannot recognise it and shows a plain `idle`.
- A subagent is continued by its runner alone; when the runner gives up, its turn ends and its parent is told.
- A subagent that works when its unit reaches 8 hours is still ended in the middle of its turn; only a waiting one is suspended before.
  (Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md):) once step 9 of ADR-5806 is merged, a waiting one is ended with its archive instead of being suspended.
- A suspended subagent goes on after a renewed login when its next try is due, up to 30 minutes later, because it holds no gateway that shows the renewal.
- A subagent that works at the moment its credential is deleted still ends at once, and its parent is told.
  A subagent that has not started and a main session get no order that waits; a main session is continued by the hub once a credential is stored.
- The row of an instruction does not name its subagent, because its parameters are sealed.
  While one subagent of a session stands still, an instruction to another resting one counts as work only from the moment that one starts to work, seconds later.
- A suspended subagent without an access that nobody has instructed waits for nothing, so its task shows no missing access and nobody is told.
- While the order of a subagent waits for a login or a credential, no try is made and none is counted, so this wait ends with the access, with the subagent's stop or with its task.
- A restarted runner no longer knows which credential was refused, so it tries the one it finds once.
- The parent's device knows the wait of a subagent on another device as of its last read of the device state; a new time of the next try reaches it with the next read.
- A turn on another device whose end arrived counts as running until its last outputs settled, at most 30 seconds.
- The stored state of the task is `pending` with the reason `model_retry` while the continuation is due and nothing else of the task waits ([ADR-4759](4759-a-wait-has-a-state-of-its-own.md) section 5).
  Once nothing continues it, the state is `idle` with the class of the refusal; the continuation finds the task in both forms.
  The record `working/github_wait` belongs to the code pull request of E-106.
- The record for a silent device of a task without an open pull request (unknown instead of waiting for a person) belongs to the same code pull request.
- A runner shares an answer only among its own sessions, so each device asks for itself.
- An access without a key, such as an API key, shares no answer.
