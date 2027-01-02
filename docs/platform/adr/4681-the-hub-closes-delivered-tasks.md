# ADR-4681: The hub closes delivered tasks and wakes a task for its open to-dos

Status: Accepted (2026-12-31).
It extends [ADR-387](387-tasks-the-system-books-as-completed.md) section 1: the system also books tasks without a pull request.
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md): a merge whose clean reviews the hub read itself waits for no device.
It extends [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md): its wakes also serve open to-dos.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41), [E-66](../KONZEPT.md#e-66), [E-88](../KONZEPT.md#e-88), [E-105](../KONZEPT.md#e-105), [E-106](../KONZEPT.md#e-106)
- Deviates from DESIGN.md: no
- Summary: A finished task needs no person to close it.
  The hub closes a task once its result is delivered and nothing of it is open, with or without a pull request.
  A task whose pull requests all ended while to-dos of it are open is woken once per state of its list.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Since 2026-12-30 every close by the hub had the reason `pulls_done`; every task without a pull request was closed by a person.
- Five finished tasks were closed by hand on 2026-12-31, for three causes:
  - Two (01a2c7f1, 01a2c659) had only merged pull requests, and `task.complete` had succeeded.
    The hub had booked the merges itself, which leaves the review facts unread until a device reports them (`obligations.waits_for_facts`), although the hub's own rows held both reviews.
    Other tasks closed 8 to 36 minutes after their merge for the same reason.
    For 01a2c659 the audit cannot exclude an open obligation instead: its last pull request was reviewed only after its merge.
  - One (01a2c761) was reopened by its status after its last pull request ended.
    The rule waits for another outcome then, and none could come.
  - Two (01a2c928, 01a2c9aa) were reviews without a pull request of their own, which the rule never books.
- An open to-do keeps a task open, and nothing brought its session back to it.

## Decision

### 1. The hub's own clean facts end the wait for review facts

A merged link does not wait for a device's review facts when all of this is true:

- the hub's records tie the core pull request of the link to the task,
- the reader or the reconciliation read it at or after the merge,
- Review 1 and Review 2 are at the merged head, both without a defect,
- no review record of that head holds a merge blocker,
- no person put the task into the working mode `coordinator`, whose behaviour stays as it is,
- nothing of the task waits and no device of it is silent (section 6).

Everything else waits as before, so missing facts are never taken as clean ones.
The hub writes no facts in the name of a device (`hub.merge_review`): a later report still opens an obligation, and a row with words stays proof of a device's read.

### 2. A delivered result closes the task

The job `contexts.pulls_done` closes a task when all of this is true (`agent_hub.tasks.delivered`):

1. Nothing of it works or waits, read from what is pending (section 6), and no session of it, subagents included, runs or starts.
   It is stored as `idle` as well, and its attention record derived now is `done/idle`.
2. The newest main session rests after a turn that ended normally.
3. That turn gave an answer after the newest prompt; no prompt waits, and no person stopped or interrupted the session.
4. 15 minutes passed since then.
5. Nobody reopened the task since that turn began.
6. Every pull request it opened ended and owes nothing, and none its own work is in is open.
7. No to-do of it is open.
8. The early-stop check has no case for that turn end, or found it legitimate, no early stop of an earlier turn is unsettled, and the guest proved that it checked that end (section 7).
9. No wake for what that turn left at work may still come (`agent_hub.tasks.pending.unread_sql`).
   An operation or a subagent that ended after the turn wakes the agent, which has not read the result before: the record is `blocked/result_unread`, and the next turn ends it.
   The rule of the ended pull requests asks the same, since that wake may arrive after the merge.
   - Only what wakes the session counts, by the rules of the device (`agent_runner.pings.wake`): its own operations and its direct subagents, but no operation of the class `ask`.
     While a person has the task in the mode `coordinator`, what that mode leaves quiet does not count either: `browser.close`, `mac.release`, `subagent.stop`, `workvm.release` and a subagent the session stopped itself.
   - The device tries for one hour. 75 minutes after the operation or the subagent ended, its wake is lost, and this point holds the task no more: it closes when the other points hold, and otherwise its record names the next reason.
     The agent of such a task never read that result; a prompt opens the task again.
   - The hub's own wake for the same end ([ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md)) comes first: while it runs, the record is `blocked/wake_pending` or `blocked/wake_unknown`, and no rule but the agent's own report closes the task.
     `blocked/result_unread` remains for an end the hub asks nobody for, or whose wake the device took without a turn that followed.
     When the hub gave up, the record is `blocked/wake_undelivered`, which tells the people: such a task is not closed as a delivered result, while one whose pull requests all ended closes after the 75 minutes.
10. The close loses nothing (section 8).
11. No working mode, orchestrator, process analysis or urgency hold leads it.
   The mode `auto_merge` leads no task: it only decides about pull requests.

- What the hub cannot tell keeps the task open.
- The close is audited `task.close {by: system, reason: result_delivered, at, pulls?}`, and a prompt reopens the task.
- 15 minutes is the time the hub gives a wake to reach its session, so the close overtakes nothing the platform still hands over.
- A pull request the task only read, reviewed or commented on is another task's.
- The rule is read without a lock and again under the task's lock, so a second pass, a second process and a restart close a task once.
- It applies to every task that rests today, at most 200 looked at per pass.
- The close starts no turn of a session.

### 3. Open to-dos wake the task

The job `supervision.todos` wakes the main session of a resting task that has open to-dos and no open pull request (`agent_hub.supervision.todos`).

- The wake uses the rows, notices, bound and escalation of ADR-1490.
  Rows about to-dos and rows about pull requests are told apart and never decide each other.
  The list of the devices and the attention record read the newest row of each kind, so neither hides a wake or an escalation of the other.
- The prompt names each to-do by position, ID and pull request of origin, because its words are sealed, and asks for a follow-up pull request.
- One state is woken once: the open to-dos and the number of ended pull requests.
- At most two wakes follow one input of a person.
  Then, or after a wake that changed nothing or did not arrive within 15 minutes, people see `blocked/pulls_unfinished`.
- One pass wakes at most ten tasks, since each wake is a turn of a session.
- The hub never drops a to-do.
  For one that is no longer valid the prompt asks the session to mark it done with the merged pull request that settled it, which is audited and can be opened again.
- It follows the switch `task_todos`, without which no to-do holds a task, and not `pull_supervision`.
- It wakes nothing while a session of the task, subagents included, runs or starts, while something of the task waits (section 6) or while its device is offline, and no task a person put into the mode `monitor` or `coordinator`.
  A wake ordered before the device went offline keeps its bound, and a retired device holds back none, so people see such a task.

### 4. An unchanged task costs a pass nothing

Both jobs run every minute, and each reads its candidates with one statement over the tasks that are not closed, by a partial index.

- A pass looks at a task only during five minutes after something of it changed or its waiting time passed: its state, its attention record, a to-do, or the bound of an undelivered wake.
- An event elsewhere that may have finished a resting task names it and begins the pass at once (`agent_hub.tasks.looks`, `agent_hub.tasks.signals`): a final decision of the early-stop check, the end of a pull request the task took part in, the return of its device, the report of its rest (section 8), the deletion of the VM of one of its main sessions and a change of its working mode.
  An event names a task only; the pass decides from the rows as they are.
  The deletion counts whether the device reports it or the retirement of the device records it, and it also begins the job that books the agent's own report if that waited for it.
  The return of a device and the end of a pull request name a task without an open to-do once it rested 15 minutes, because no close is due before, and one with an open to-do at any time, because its wake is due two minutes after the end of the turn.
  A change of the working mode and the deletion of a VM name their tasks at any time, also without a to-do.
- Otherwise it looks at the task once an hour, in the minute its ID names, as the safety net for a lost event and for a hub that did not run.
  What that look alone finds is logged as an error, because the event that should have shown it was lost ([E-105](../KONZEPT.md#e-105)).
  The first hour of a hub process is excepted, since it makes up for the time no hub ran.
- A look that decides nothing only reads: it takes no lock.
- A step that writes waits for a lock only for a moment; a refused one is rolled back and repeated soon ([ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7).
- No position a restart could lose decides when a task is looked at.

### 5. No setting and no mode is needed

Closing and waking work without the workgroup setting `hub_leads` and without the working mode `coordinator`.
They switch neither on, make neither a default, and leave a task a person put into the mode as it was.

### 6. A wait is no end

Under [E-106](../KONZEPT.md#e-106) a task that waits has not ended, so no path of this decision closes it.
The stored state `idle` alone proves no rest today, because the hub still stores some waits so.
The paths therefore read what is pending, in one place (`agent_hub.tasks.pending`).
Every rule that closes a task shares one check of it (`agent_hub.tasks.completion.waits_sent`): the rule of the ended pull requests (`pulls_done`), the agent's own report (`agent_done`) and the delivered result.

| What waits | Read from |
|---|---|
| somebody who wrote into the task | a prompt that is not delivered yet |
| a test run, a wait for checks, a subagent that was ordered, GitHub's quota | an operation of the task that is `accepted` or `executing` |
| a subagent on its way | a session in a state of the start or `resuming` |
| a retry after a refusal of the model provider, or a person once it gave up | the refused turn of a live session that no turn followed |
| model quota, the urgency rule | the wait time of a live session |
| a person | the attention record derived now |
| unknown: a silent device | a device of a live session that is offline or retired |

- The reading does not depend on how a waiting task is stored: once it has a state of its own, that state is not `idle`, and the task stays open for this reason as well.
- An operation of an ended session counts too, since nothing says that its machine stopped.
  Such a task stays open until the operation ends, at the latest by the hub's bound for it (section 9).
- The agent's own `task.complete` is no wait: it names the end, and no work follows it.
- A report of a device gets the known answer `agent` for a task that waits, and the job closes the task within a minute after the wait ended.
- This decision adds no state of a task, a session or an operation.
  The record `blocked/pulls_unfinished` of an escalated wake exists since ADR-1490: it names its cause, carries its beginning (`since`), is derived and stored in the one place of the attention record, and page, CLI and Agent API read that row.
- A closed task is an end, and `result_delivered` is the reason of its audit row.
- The states a waiting task shows are not changed here; that is the decision E-106 announces.

### 7. A turn that stopped early is no end

A turn that ends with a question in plain text, an announced step or open work has not finished its task.
The guest finds such an end ([ADR-2194](2194-sessions-work-their-task-through-to-the-end.md)) and the hub keeps it as a case.

- An early stop holds its task until something settles it, whatever turns follow.
  The newest early stop of the task's main sessions counts, and one of these settles it:
  - a later turn whose end the guest checked without a finding, while the last instruction of a person asked for work (`session.turn_checked {scope: work}`, `hub.session.worked_turn_seq`): a continuation of the hub or a person's order to go on; a later session of the task counts as well;
  - the hub's decision that the end was `legitimate`, or that the session has rules of its own for when it rests;
  - a close of the task after the stopped turn ended, also when the hub received the case later: who opens it again asks for something new.
- What settles none: the answer to a mere question, a plan or a stop (`scope: only`), a turn of the platform after it, a turn whose end nobody checked, and a report of an older guest or runner that names no scope.
  A person who asks for the state after an early stop has not said that the work is done.
- So the task never waits without a reason and an end: its record names the early stop, or `blocked/end_unchecked` where nobody checked the last turn, and a person's order to go on, the agent's own report or a close of the task ends it.
- After 15 minutes without a new turn, the attention record of such an idle task is `blocked/ended_early`, with the end of the last turn as its beginning.
  Like most `blocked` records it tells the task's owner once.
- A case of the last turn the hub gave up (`limit`, `no_progress`, `no_person`) gives that record at once, since no continuation can come.
- A case the hub decided as `legitimate`, or for a session with its own rules of rest, gives no such record.
- Neither the delivered result nor the rule of the ended pull requests closes a task with that record's cause.
  The agent's own report still does when the agent made it after the stopped turn, whatever the scope of its turn: with it, the agent named the end of the work that stop left open.
  A report made before or in the stopped turn does not close a task with that record.
- The guest keeps what the last instruction of a person asked for, as the one word `work` or `only`, in its journal database, so a wake after a suspend, a stop of the VM or a restart of its control process is checked like any other turn.
  Before, every wake after a stop of the VM for idleness stayed `blocked/end_unchecked`.
- After a restored checkpoint, and after a start without the rule, that word is unknown, because an instruction may have come elsewhere.
  The guest then reads the turn as strictly as one of work: a finding is an early stop, and a clean end is checked but settles no earlier early stop.
  The word was not added to the checkpoint, since runners refuse a checkpoint with a key they do not know.
- The absence of a case proves nothing by itself: the session may have started without the rule, its guest may be older, the check may have failed, the report named an ambiguous time, or the switch `work_through` is off.
  That switch is on in every environment (`agent_hub/features.json`), and it exists per environment only, so no organization can switch it off.
  The guest therefore says for each turn that it applied the rule and found nothing (`session.turn_checked {rule, scope}`), and the hub keeps the turn end that report proves (`hub.session.checked_turn_seq`).
- A turn with neither a case nor that proof is `blocked/end_unchecked` and is not closed as a delivered result.
  The rule of the ended pull requests closes it as before, since the merge is its proof, unless an earlier early stop is not settled.
- An older guest or runner sends no such report, so its turns stay unchecked; the version of a runner decides nothing here.
- The job `contexts.pulls_done` writes both records, since time makes them and no event; the page, the CLI and the Agent API read the one stored row.

### 8. A close loses nothing

A close stops the sessions of a task, and their devices then remove their files.
What git does not hold is gone, and so is a text a person has typed into an attached terminal and not sent.

Every close the hub makes later than the end of a turn therefore needs a proof (`agent_hub.tasks.pending.unsaved_sql`): the rule of the ended pull requests, the late booking of the agent's own report and the delivered result.
The first of these that holds keeps the task open and is the reason of its record once it rested 15 minutes:

| Reason (`blocked/…`) | What is missing | What ends it |
|---|---|---|
| `pull_missing` | a session changed a repository, and no pull request of the task is open or merged | a pull request, or a person closes the task |
| `files_unknown` | no report of this rest, one that cannot say what git holds, or a live subagent with files of its own | the report of the device, or the end of the subagent |
| `terminal_open` | a terminal is attached, or was and the workspace is not checked since | it is closed, and the device reports the next check |
| `files_unsaved` | files or commits git does not hold | they are pushed, or a person closes the task |

- The close removes the files of every main session the task had, on whatever device, so each of them that worked is asked; the record names the word of the newest one first.
  An earlier session holds nothing once the hub recorded that its files can no longer exist.
  Two records say so, and only these:
  - its VM is deleted (`hub.vm.state`), also by the retirement of its device;
  - it ended, and the task was closed since it began: that close gave its files up, and the device removes them even when the task was opened again.
  That a later session took the work over was not chosen as a proof: it starts from a checkpoint, which may be older than the last files, and which names what is lost but does not hold it.
  The newest session always counts, since the next prompt goes on with it.
- The runner reports each rest of each main session of a task, also of one that ended: `session.rest {workspace, terminal, attaches, checks}`, once after the checkpoint of the turn's end and again when an answer changes.
  An attached terminal is reported at once; after it is gone a new checkpoint comes first, since the person may have changed files.
- A turn can end normally and its conversation still not be savable: it has no complete turn, or it is over its limit.
  The guest then refuses the export, and names in the refusal whether git holds the workspace, so an empty or clean workspace lets the task close.
  A later request of the same rest that brings no answer, for example because the VM is gone, takes none away; one that was dropped without any answer is made again every hour while the session is idle or suspended and its VM exists.
  A session that ended is never asked again by a time of the device, only for an event: a push of its commits, the end of a terminal or a late record of its guest, while its VM runs.
  Asking ended sessions by the same schedule was not chosen: a device adds no retry of its own ([ADR-820](820-a-device-decides-nothing.md)).
  One that is or was the main orchestrator is never asked.
- The runner itself can end a main session in the middle of its turn: its guest does not answer any more, or it is stopped while its VM does not run.
  Maybe no record of the guest ever follows, so the runner marks the rest itself (`contexts.store.turn_cut`) in the transaction that ends the session.
  Nothing is known of its workspace, so the session is `files_unknown` at once, until its guest still reports the end and answers, or a person closes the task.
  Once a later main session took over, the deletion of its VM ends that hold as well.
  A request that is due at once was not chosen: it would keep a VM that never comes back from being replaced.
  A checkpoint that began during the turn is no answer for the rest.
- The hub binds the report to the session's newest transition, so the report of an earlier rest proves nothing.
  That holds only when no report is queued behind the transitions of a later turn.
  So the runner queues each report in a transaction of its own that first locks the row of the session and reads it again; the begin and the end of a turn write the same row in the transaction of their transitions, and the outbox numbers its items in the order of the commits.
  A number of the turn in the report was not chosen: it would repeat what the order already proves, and the hub would need a second count of turns.
- An open terminal holds the task before anybody can type into it.
  The device counts each terminal of a main session in its store before it grants it, and names the number when it joins the tunnel (header `Agent-Terminal-Attach`).
  The hub stores that number under the lock every close takes, and only then pairs the two ends; a task that was closed first refuses the join.
  The hold ends with a report that covers the number (`attaches`), which the runner sends only after the terminal is gone and the workspace was checked again.
  So clean reports that wait in the outbox of the device, a short terminal and a restart of the runner close nothing.
  A time limit for the hold was not chosen, since a person may think longer than any limit.
- The session of a main orchestrator is a main session like every other here: its terminal is counted, and nobody gets it before the hub holds the task.
  An exception was not chosen: the delivered result leaves an orchestrator's task open, but the other two rules do not, and a session may have reported `git` before it became the orchestrator.
  No checkpoint is ever taken of it ([05-runner.md](../spec/05-runner.md) §17.6), so nothing can check the files the person leaves.
  The terminal therefore ends the answer of before, and the runner reports `unknown` with the number at once: the task stays `files_unknown` until a person closes it.
- The device grants the terminal only once the hub holds the task: it joins the tunnel first, and the hub's answer names the stored number (header `Agent-Terminal-Held`).
  Without that answer nobody gets the terminal: the hub is of an older release (`flow_unavailable`), or it cannot be reached (`upstream_unreachable`).
  The window names the reason and tries again by itself.
- Nothing else counts as the proof, since each other sign can be there while the hold is not:
  - a hub with `contexts.api` 4 from before this header stores the number, but forgets a session that never worked as soon as a report covers its terminal;
  - an acknowledged report may have been rejected, because the outbox of the device moves on behind a rejected item as well;
  - an open task in the device state is open only at that moment.
- A hub that closes no task by itself (`contexts.api` below 3) is refused like every older one.
  The device cannot tell it apart safely: the number it read may be old, and a hub updated later knows nothing of the terminal and would leave out a session that never worked, with the files the person left.
- The release brings the hub before the runners, so the refusal appears only beside a hub that was set back, and ends with its update.
- A stored hold changes what the record says, so the join announces it (`terminal.held`) and the record and its frame follow after the commit, outside the request ([ADR-4783](4783-a-task-says-why-it-stands-still.md) section 6).
  The report that ends the hold derives the record itself.
- Git holds a file only with its content, its execute bit and its type: a tracked file whose execute bit changed, or that became a link, is unsaved like one whose content changed (`files_unsaved`).
  The runner keeps the executable files of the commit a directory stands on and sends them with the export.
  Where the modes cannot be compared - a guest without `CONTEXT-TREE-MODES`, a directory imported without git's modes, or a commit recorded before the runner kept them - equal contents prove nothing, and the rest is `unknown` (`files_unknown`).
  This holds for the checkpoint and for the refused export alike, and only for the rest: a switch of the VM is not held by unknown modes.
  The modes go as one bit per path (`CONTEXT-MODE-BITS`), since the paths by name could take a large repository over the limit of the request, and then nothing of it was counted.
  When the bits do not fit the names are tried, which are shorter for few executable files.
  Known modes that fit in no form the guest takes leave the workspace uncounted (`files_unsaved`), which also holds the switch of the VM: without the modes a changed execute bit would count as saved, and the switch would delete the only copy.
  A `git` stored before the update may rest on contents alone, so the update ends each one: the device reports `unknown` at once, behind every report that still waits, and then checks the workspace again while its VM exists.
  The queued correction triggers that check, not a time: the runner orders nothing by a schedule of its own.
  The old answer of a session that ended before the update is not checked again: the session may have been the main orchestrator, which is never checkpointed.
  It stays `files_unknown` until a person closes its task, or until its VM is deleted once a later main session took over.
  A checkpoint still due for such a session stays due where the verified log of its organization says that it is not private, since only a private organization has an orchestrator: otherwise the next session of the task would lose the conversation.
  It also stays due on a device of an organization itself, where no session can be the orchestrator, and for a session without a mark that ended after the runner began to keep the lasting mark.
  The order of the transactions in the runner's store decides that, not a stored time, because the clock of a device can be set back; the data model lists every kind of session (`runner.orchestrator_session`).
  A session whose row was written again since the mark came proves no order and keeps its due checkpoint too.
  Everywhere else it ends; the next session continues from the newest one taken before and from the messages of the task.
  A checkpoint taken before the update still goes up, and when the hub dropped its interrupted upload the cached archive is sent again as a new object, without an export.
  The runner marks a session that is the orchestrator for good (`runner.orchestrator_session`), and the update marks those that may have been one, so every other session still gets the last checkpoint its end asks for.
  Once the VM is deleted nothing is left to compare, and a checkpoint that was `git` answers for the rest.
- Git holds a commit only while a branch names it: GitHub keeps one without a branch for a while only.
  A rest on a commit that was made with `github.commit` and never pushed is unsaved (`files_unsaved`), although every file equals that commit.
  So is a checkout of such a commit by its ID.
  A checkout by ID of a commit the task did not make here stays saved, so a task that only read one closes.
- A push saves the pushed commit and the commits below it that it brought, for every session of the task on the device (`contexts.gittree.record_push_of_task`).
  So a session that went on from the unpushed commit of an earlier one saves that commit with its own.
  The pushing device knows these commits from the push itself: the commits the head reaches and the default branch does not.
  For a push to a fork, and where GitHub did not name them, it knows the task's own commits below the head alone.
- The push may also run on another device, after the task moved there.
  That saves nothing on the device that made the commit, although it receives the signed result: a device of the workgroup can sign a result of an operation the hub never registered.
  The earlier session therefore stays `files_unsaved` until its VM is deleted or a person closes the task, which keeps a task open and loses nothing.
  Only a result the hub confirms for that operation could count, and the device would have to hear of it at once; neither exists yet.
- After a push the device asks each resting session whose commit was saved again, and the pushing session too, whose turn may have ended before its push.
  It asks as soon as the push is stored, not at its next poll.
  An export that is under way at the push may have read the commits before it, so its answer does not count and the session is asked once more.
  A session that ended and whose VM does not run is not asked: it is `files_unknown` until the VM is deleted.
- A commit the push did not name stays unsaved, which keeps a task open and loses nothing.
  That holds for the commits below a push from before the update of the runner as well: what the device kept of such a push names its head alone.
- Like unknown modes, an unpushed commit changes only the answer for the rest: the checkpoint names the commit, so it holds no switch of a VM.
- A session without a repository has nothing in git to compare: an empty workspace counts as saved, and files it left count as unsaved.
  Such a task closes when it left none, and names the reason otherwise.
- A task whose main sessions never worked and never had a terminal has no files and needs no proof.
  A terminal changes that: its person may leave files in a session that never worked, so the session counts until a report that covers the terminal says that git holds them all.
  After that report it counts no more, so it hides no unsaved files of an earlier session.
- The booking of the agent's own report at the end of its turn needs no proof: the agent named the end while its session still ran, and no checkpoint of that rest can exist yet.
  It named the end of its own session only: the earlier main sessions of the task need their proof then too (`earlier_unsaved_sql`).
  Only the transition that ends the reporting turn itself is that booking (`working` to `idle`, and not a turn that was cut).
  Every later refresh of the task asks for the proof, whatever caused it: a suspension of the resting session, the end of an operation or of a subagent, or the end of a wait for a pull request.
  The hub looks again right after the device's report of the rest, so a clean task closes without waiting for the next pass.
- A close by a person needs no proof at any time: it is the person's decision, and the record names the reason before it.
- An older runner sends no report, so none of these closes happens on its device until it is updated; the runner sends the report only to a hub that takes it (`contexts.api` 3).
  A runner whose report names no `attaches` proves nothing either: its tasks stay `files_unknown`.
  A hub with `contexts.api` 3 holds no task for a terminal, so an updated runner tells it `unknown` instead of `git`, and reports the rest again once the hub names 4.
  One without `checks`, or with fewer than the hub asks for (`agent_hub.tasks.pending.CHECKS`), may call a workspace saved whose execute bits changed or whose commit no branch names, so its `git` is `files_unknown` too.
  The runner sends `checks` to a hub with `contexts.api` 5, and reports the rest again once the hub names it.
- The update of a runner checks each resting session that did not end and whose VM still exists once more, because the runner before may have forgotten a terminal and did not look at commits.
  It also marks the rest of each main session that the runner before ended in the middle of its turn.
  An idle or suspended session whose VM is stopped stays `files_unknown` until the VM runs again.
  One that ended and whose VM does not run is not asked, also not after a terminal on it is gone, unless its checkpoint was due already: nothing starts a VM for it, and a due request would keep the VM from being replaced, whose deletion ends the hold.
  One that ended before the update is not asked at all unless its checkpoint was due already, also while its VM runs: it stays `files_unknown` until the VM is deleted.
  `20270102052000_former_orchestrators` ends also a due checkpoint where the session may have been the main orchestrator.
  It may have been the main orchestrator, which is never checkpointed, and once the runner before deleted its orchestrator row nothing tells it apart.
  The runner marks a session that is the orchestrator for good (`runner.orchestrator_session`, 05-runner.md section 17.6), so it is not asked either once that row is deleted, also when its last request is dropped only afterwards.
  So each task that rests today is `files_unknown` until the runner of its device is updated.
  The updated runner then asks its resting sessions in its first rounds, at most 32 in each.
  A directory whose modes nobody recorded stays unknown until the next `github.checkout` or the deletion of its VM: the next switch of the VM to a new golden ends it for an ended session.
  A person can close such a task at any time.

These four reasons, `result_unread` (section 2) and `end_unchecked` (section 7) are no result:

- Their state word is `unknown`, "Unknown" on the page and in the CLI, with the reason beside it; "Failed" would claim a failure nobody saw.
- They count in the situation `stuck` and in the overview of the tasks without an agent, never in `result`.
- They start no notification, and a hosted orchestrator hears of the end of the turn once: a device that proves nothing is the usual case until it is updated, so each resting task would tell its owner a second time.

### 9. Everything that keeps a finished task open

The words are those the rules return (`agent_hub.tasks.delivered.held`, `agent_hub.tasks.completion.waits`, `pending`); a rule that finds none of them closes the task.
"No limit" says that no time ends the reason: the task stays open, visible in the overview, until what the third column names happens.
For every row a person can close the task at once, and the close by the hub follows within about a minute after the reason ended (after an urgency hold, whose end is no event, within an hour).

| What keeps it open | Holds | Who ends it, and after what time |
|---|---|---|
| The quiet time | the delivered result | time, 15 minutes after the end of the turn |
| A prompt that is not delivered | every rule | the device, once it hands it over; no limit while the device is away |
| An operation under way | every rule | the machine that runs it, or the hub after the times below the table |
| A session that runs or starts, subagents included | every rule | the session itself, or the start's own time limits |
| A refusal of the model provider | every rule | the retry the platform makes, or a prompt of a person once it gave up; no limit |
| Model quota, the urgency rule | every rule | the quota's reset or the end of the hold; no limit here |
| A silent device | every rule | the return of the device; a retired one never returns, so a person closes the task |
| A question, an approval, a refused operation or another record that needs a person | delivered result, ended pull requests | the person; no limit |
| `ended_early`: a turn stopped before its work was finished, and nothing settled that since | delivered result, ended pull requests, an own report made before that turn ended | a later turn checked as the end of work, or the check's decision that the end was legitimate (section 7); no limit |
| `end_unchecked`: nobody checked the end of the turn | the delivered result; the ended pull requests only with an earlier early stop that is not settled | the next checked turn, with such an early stop one that was checked as the end of work; no limit |
| `wake_pending`, `wake_unknown`: the hub wakes the agent for the end of a step (ADR-4685) | delivered result, ended pull requests | the next turn, or the hub, which gives the wake up after the times below the table |
| `wake_undelivered`: the hub gave that wake up | the delivered result | the next turn, begun by a prompt or by the wake the returning device still delivers; no limit, and the people are told |
| `result_unread`: the agent has not read what its turn left at work | delivered result, ended pull requests | the wake and its turn, at the latest 75 minutes after the operation or the subagent ended |
| `pull_missing` | every later close | a pull request of the task; no limit |
| `terminal_open` | every later close | the person who closes the terminal, and the check of the device after it; no limit |
| `files_unsaved` | every later close | a push, or the removal of the files, in a next turn; no limit |
| `files_unsaved`, `files_unknown` or `terminal_open` of an earlier main session | every close of the hub | its device, a push of its commits by the task, or the deletion of its VM; no limit |
| `files_unknown`, the report is on its way | every later close | the device, after the checkpoint of the turn's end |
| `files_unknown`, a dropped checkpoint | every later close | the device, hourly while the session is idle or suspended and its VM exists; else an event or a person; no limit |
| `files_unknown`, a live subagent | every later close | `subagent.stop`, the end of its parent or the runtime limit; a subagent at rest without a limit has none |
| `files_unknown`, the device cannot say (the cases are below the table) | every later close | the next turn on an updated device; no limit |
| An open to-do | every rule | the task, woken for it at most twice for one input of a person; then `pulls_unfinished` shows it to people, no limit |
| An open pull request, or one whose link is not known yet | every rule | its merge or its close, and the report of its link; no limit |
| An obligation of a merge | every rule | the review or the fix it asks for; no limit |
| Review facts of a merge | every rule | the hub's own clean facts (section 1), else the report of a device; no limit |
| Somebody reopened the task | delivered result, ended pull requests | the next turn that ends normally; for the ended pull requests also a new outcome; no limit |
| A person stopped the session or interrupted the turn, the turn was cut, or it gave no answer | the delivered result | the next turn that ends normally; no limit |
| A session that never worked, or a main session that ended | the delivered result | a prompt; no limit |
| A working mode but `auto_merge`, a hosted orchestrator, a process analysis | the delivered result | the end of the mode or of the analysis; an orchestrator's task is not meant to end |

- The hub ends an operation nobody decided after 10 minutes, one nobody began after 30 minutes and one that is `executing` after 4 hours.
  A test run gets 10 hours, and a type that waits for a subagent, a person or an ordered machine 24 hours (ADR-4685 section 3).
  This holds for an operation of an ended session too; there is no limit for `executing` in the mode `coordinator`.
- The hub gives up a wake after 22 minutes while the device is online and after one hour while it is offline, at most about 90 minutes when it changes.
  There is no limit while the session holds its prompts on purpose (credit, budget, model quota).
- The device cannot say whether files are saved when its runner or guest is older, when its guest lacks the export route, when neither the conversation nor the workspace can be read, when the file modes of a repository cannot be compared, or when the VM is gone before it answered.
  The modes are known again after the next `github.checkout` on an updated device.
  It can never say it for the session of a main orchestrator after a terminal; a person closes that task.
- "Every later close" are the three rules of section 8; the booking of the agent's own report by the transition that ends its turn asks these questions of the earlier main sessions only, and every later booking of it asks all of them.
- The rows with no limit are meant so: the hub has no proof there, and a guess could lose work or answer for a person.

## Consequences

- Time decides both, not an event: a task closes up to a minute after its quiet time, and a wake is ordered up to a minute after the grace of two minutes.
  Both then reach the page and the device over their open connections.
- Within an hour after the deployment the passes wake the resting tasks with open to-dos, ten per minute at most.
  They close no task as a delivered result whose last turn ended before the update of its device, since nobody checked that turn; one whose pull requests all ended closes once its updated device reported its rest.
- An event that finishes a task that rested long enough closes it in the pass it begins; only one the hub lost waits for the hourly look, and the log names it.
- A finished task whose device was retired stays open until a person closes it.
  An earlier main session on a retired device holds no task: its VM is recorded as deleted.
- A task stays open for the unsaved files of an earlier main session, also after its successor finished the work.
  No prompt can save them once that one ended, so the CLI and the window say so and name what helps: look at what it left, or close the task.
  The attention record holds a reason and no session of it, so the words say that an earlier session may be meant and not which one.
- A conversation somebody leaves for 15 minutes is closed; the next prompt opens it again.
- A task that ends with a question in plain text stays open while the early-stop check has not found the end legitimate.
  So does a task whose pull requests all ended.
- A finished task whose last turn nobody checked stays open until a person closes it or a checked turn follows.
  Today that is every turn from before the update of its device and every turn of a session that started without the rule.
  Each of them counts as stuck and unknown after 15 minutes, so the number of stuck tasks grows until then.
- Where an environment switched `work_through` off, no turn there would be checked: no task without a pull request would close as a delivered result, and each would count as stuck and unknown after 15 minutes.
  Tasks whose pull requests all ended would still close.
- Tasks of ended pull requests closed without a look at the device before; one with a live subagent, a result its agent has not read, unsaved files or a device not updated yet now stays open with its reason.
- The guest checks only a turn whose instruction asked for work, so a question that ends the answer to a mere question is not found, and such a task closes unless an earlier early stop is not settled.
- A task whose agent stopped early and whose person then only asked for the state stays open although the platform wakes its agent later: those turns keep the scope of the question.
  The person's next order to work, the agent's own report or a close ends it.
- An open task with an early stop from before this rule stays open until its next turn on an updated device: whether a turn since then ended work was not kept.
- A task whose facts the hub cannot read as clean, such as one of a repository it does not keep, still waits for its device.

## Alternatives

- Asking the agents to request `task.complete` more reliably: they did, and the hub held the task all the same.
- Writing the hub's facts into `hub.merge_review`: a row with words there proves a device's read, on which a to-do of another task may be settled.
- Closing a task without a pull request at the end of its turn: a person in a conversation could not answer first.
- Closing a task with old to-dos after some time, or dropping them: real work would be lost unseen.
- Looking at every resting task in every pass: it reads the same unchanged facts each minute, for each task.
- A table and a notice kind of its own for the to-do wakes: a second mechanism beside ADR-1490, and an older runner would not hand the new kind.
