# ADR-4783: A task says why it stands still and what the hub does next, and the hub counts the standstills without a reason

Status: Proposed (2026-12-31).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (the attention record gets a stored next step of the hub and the beginning of the whole standstill).
Builds on [ADR-4759](4759-a-wait-has-a-state-of-its-own.md), whose task states say whether a task works, waits or is unknown.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101) (stored state), [E-105](../KONZEPT.md#e-105) (pushed), [E-106](../KONZEPT.md#e-106) (a wait is not work)
- Deviates from DESIGN.md: no
- Summary: The attention record of an open task keeps, beside its reason and its beginning, what the hub does next with the task and since when nothing of it has worked.
  The task page and the CLI show all of it from that one record.
  A background job writes one audit row per cause of a standstill of a task with open work, which says whether the record names a reason.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The record had a reason, a beginning and the next step a person may take (`next_action`), but it never said what the hub itself does next.
- The card "Agent" of a task showed the state word and the reason, not since when, and it left out a reason it had no words for.
- Nobody could count how often a task with open work rests without a named reason.

## Decision

### 1. The next step of the hub is stored

- `agent_hub.attention.derive.hub_next` derives it with the record, and `hub.task_attention.hub_next` keeps it; the API, the stream frame `attention`, the page and the CLI read it.
- It follows the facts, the category and the state word.
  Only five reasons are named (`quota_choice`, `pull_hub_merge`, `pull_person`, `pulls_unheard`, `result_unread`), so a reason a later change adds has a next step without a change here.

| Value | When | Meaning |
| --- | --- | --- |
| `person` | `needs_decision`, `pull_person`, or `blocked` while nothing moves the task on | a person has the next step |
| `continues` | a wait, a pause, a start, an untaken prompt or a due close | the task goes on by itself |
| `works` | the category is `working` | nothing stands still |
| `merges` | every open pull request only waits for the hub's merge | the hub merges it |
| `watches_pull` | the task rests and has an open pull request of its own | the hub keeps reading it |
| `nothing` | everything else | the hub starts nothing by itself and may close a delivered task |
| `unknown` | the category `unknown`, a silent device, or a record from before this change | nobody knows |

- A closed task has none.
- Whether something of the task works is the state of the task (ADR-4759) and is not derived a second time here: only the state `working` is work.
  The wait for a test machine, a subagent, a check, a mail or GitHub's quota is the category `pending`, whose reason is the cause.
- A device is silent while it is offline or retired.
  A task that would go on says `unknown` while a device it depends on is silent, since the time the device went silent.
  So does a resting task with an open operation on a silent device: nobody hears its end.
  So does a resting task whose agent's device takes no notice of the hub (`pulls_unheard`, [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 10): its `since` is the beginning of that silence.
  A record that asks a person, is stuck or already names who has its pull request keeps `person` or `merges` beside a silent device: the next step does not depend on the device.
- A task whose runner does not say whether a test waits or runs (`unknown/test_unreported`) has no `stands_since` and is not counted, since nobody can tell whether it works.
- `needs_decision/quota_choice` says `continues`: its owner may choose DFX access, and without a choice the task goes on when the quota is back.
- A stuck task (`blocked`) with an open pull request says `person`, not `watches_pull`: the open pull request must not hide that somebody has to act.
- `nothing` says that the hub starts nothing by itself, not that the task stays open: a resting task whose result counts as delivered is closed by the hub ([ADR-4681](4681-the-hub-closes-delivered-tasks.md)).
  Whether it will be is known only after a quarter of an hour of rest and by reads the record does not hold, so the record promises no close, and the page names the close as a condition behind the i symbol.
- A resting task whose session holds a prompt no turn took yet says `continues` (its record: section 2), also a stuck one or one whose end is not proven, or `unknown` while the device of its session is silent; and so does one whose pull requests all ended while nothing else keeps it open: the job `contexts.pulls_done` books it within its next passes.
  Reviews the hub read itself as clean count there as in that job.
- A resting task whose end the hub cannot prove ([ADR-4681](4681-the-hub-closes-delivered-tasks.md)) says `person`, except `result_unread`: the wake for that result may still come, and its bound ends the record, so it says `continues`, or `unknown` while the device of its session is silent.
- A pull request the hub knows as merged or closed is not open, also while its link is not ended yet.
- `watches_pull` promises no wake: whether the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) wakes the task depends on the repository and its rules.

### 2. A wait is a wait

- `model_retry` stands in `blocked`, and only for a resting task ([ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) section 4): a task of which something works shows that work.
  It stays quiet like the wakes of [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md): no notification, no event of an orchestrator, and a task that has one is not finished (`agent_hub.attention.derive.QUIET_WAITS`).
- The notice `task.idle` is held back while the task waits that way, and decided when the wait ends.
  A wait that ends without a turn sends the signal `attention.rested`, also where the task has an open pull request, and the notice follows it.
  A prompt that came in the turn and still waits then is no rest yet: the signal is sent when it ends without a turn as well.
  Such a prompt holds the notice back after every turn, not only after a refused one.
  Only the record says so: where an open step or an open pull request hides the prompt from the record, the notice comes at the end of the turn.
  Where a shorter turn follows, its end tells of the long one before it.
  Both only as long as no person wrote in between and nobody was told since, neither the owner nor an earlier one.
  The hub decides this in the transaction that writes the notice, under the global audit lock and the lock of the task: a task that went on meanwhile is not told as resting, and two hub processes tell one rest once.
  A wait for these locks is bounded, and a refused one is repeated at once.
- A task whose agent the hub is waking says `continues`, while the agent's device is silent `unknown`, and `person` once the hub gave up; all three keep the end of the step as their `since`, and `diagnose` names them with their own findings.
- `since` of a wait in `blocked` that ends by itself is the beginning of its own reason, also after another such wait (`quota_wait` to `urgency_hold`), and what follows it begins with its end.
  In `pending` and `unknown` it is the beginning of the wait or of the silence, as ADR-4759 sets it.
- Between two reasons a person has to act on `since` begins again as well (`question` to `approval`), so it is always the beginning of the reason the record names; another object of the same reason keeps it.
  This changes ADR-076, which kept it there for the order of the lists: such a task takes its place by its present reason, and `stands_since` keeps the beginning of the whole standstill.
- A resting task whose live main session holds a prompt no turn took yet is `pending/device`, state word `waits`, and not `done/idle`: a task that goes on by itself has no finished result ([E-106](../KONZEPT.md#e-106)).
  It is the cause `device` of ADR-4759, the wait for a computer to take the work, so no client needs a new word; the task itself stays `idle`.
  It comes before the reasons of an end the hub cannot prove, because the prompt's turn may still finish what the last one left open, and after everything else of rule 6 of ADR-076.
  Its `since` is the time the prompt came, or the end of the turn it came in; another prompt beside it changes nothing.
  `blocked/wake_pending` would name a step that ended, and there is none.
- A resting task the hub is about to book as finished stays `done/idle` with `continues`: its result is there.

### 3. The beginning of the whole standstill

- `stands_since` is stored with the record: since when nothing of the task has worked, whatever reasons the record named since; it is null while something works and for a closed task.
- `cause_since` is stored beside it and not served: since when the reason has said why the task stands, or has not.
- A record from before this change takes its own `since` as the best known beginning.
- A standstill after work, or after the task was closed, begins when the hub sees that nothing works any more, never with an older time the record names (the stop of a turn a test outlasted, the capture of a step opened again).
  Only the silence of a device counts from its own time, while it is at most two minutes old: an older one was seen while something else still worked.

### 4. The display

- The card "Agent" shows, for an open task no agent works on, the record's `since` (section 2), since when nothing of the task has run where that is earlier, and what the hub does next, below the state line with the reason.
  While `hub_next` is `unknown` it says since when no work is known and that nobody knows whether anything runs, never that nothing has run.
- A reason the page has no words for reads "Reason unknown"; the page never shows a code.
- `task show` and `task wait` name `agent_reason`, `agent_since`, `stands_since`, `wait_until` and `hub_next`; the lists carry them with the record.
- `diagnose --task` and the window of a task name a resting task by the same record: `task_idle` where the hub does nothing more, else what it does next, which is not healthy.
  A task that works or waits keeps the finding of its state (ADR-4759), unless its record asks a person or the device its wait depends on is silent.
  An agent the hub is waking keeps its healthy finding `task_waking` of ADR-4685.

### 5. The count

- The job `attention.standstill` runs every minute, outside every request.
- It counts an open task of which nothing has worked for ten minutes and which has open work, once per cause (`cause_since`), as the audit row `task.standstill {reason, named, open, stood_s}` of the task.
- `named` is false for the reasons that do not say why a task stands (`UNNAMED_REASONS`); the target is that no such row is written.
  `idle`, `pull_late_silent`, `pull_undecided` and `pull_unread` say only that it rests.
  A task of which something works stands nowhere (`stands_since` is null) and is never counted, and every wait names its cause.
- A cause begins again only when the reason starts or stops to say why the task stands: a second named reason after the first is the same standstill, and a rest without a reason after a named one is counted when it has lasted ten minutes itself.
- `stood_s` is the age of the whole standstill.

| `open` | Counted while |
| --- | --- |
| `pull` | a pull request the task opened is neither merged nor closed, nor read as such |
| `todo` | a to-do of the task is open |
| `merge` | an obligation of a merge of the task is open |
| `prompt` | a prompt was not withdrawn and no turn took it |

- The open work must be ten minutes old itself, so new work of a task that rested for days is no standstill at once.
- A prompt is taken by the rule of the delivery: each turn and each refusal of the agent's program takes the oldest one, so of two prompts sent during a turn the second waits until a second turn takes it.
- A task that waits for a place, a test machine, the start of a subagent, GitHub's quota, a continuation or its computer to take a prompt counts as named; one that asks a person while something of it works does not count.
- The search holds no lock and reads the standing records by a partial index; what it found is read again by its key under the audit lock, each task in a short transaction of its own.
  A task that met a held lock comes first in the next pass, which follows within seconds (`agent_hub.jobs.turns`); a task whose step fails is logged and holds back no other.
- One pass derives at most 100 records and counts at most 100 standstills (`PER_PASS`), and the job runs again one second later while some are left: the first pass after a deployment finds every resting task.
  A step that failed does not use up that share, so no task is lost behind failing ones.
  It searches in pages of at most 500 records (`PAGE`), each behind the last record of the one before, and reads the next page only while a part of its share is left.
- The rows are read with `list_audit` and the action `task.standstill`, as the counts of ADR-1517 are; the rows with `named` true show that the count runs.

### 6. Records nobody writes to

- Some changes write to no task, so the record follows their signal at once ([E-105](../KONZEPT.md#e-105), `agent_hub.attention.signals`).

| Change | Signal |
| --- | --- |
| a placed test is placed, begins to run or ends | `run.placement` (ADR-4759) |
| a device goes away, returns or is retired | `device.presence`, `device.retired` |
| the devices of a workgroup change while a task waits for a place | `log.appended`, `device.retired` |
| the time of a continued turn passes | `attention.timed`, which wakes the job `attention.waits` |
| a person's terminal holds the task open | `terminal.held` (ADR-4681 section 8) |

- A test and a device move the state of their task, and the record with it (`agent_hub.sessions.signals`).
  After a device the records follow that depend on it while no part of the task does: a waiting prompt or a due continuation of a resting session.
- A waiting prompt also ends without a turn: the device confirms its withdrawal, or the guest refuses it.
  The push of the device's outbox that reports it derives the record in its own transaction (`agent_hub.outbox.process`, rule 3b), so no signal and no job is needed.
- `attention.waits` derives the records `blocked/model_retry` whose time has passed and begins again when the next one passes.
  Every other wait with a time ends with the state of its task (`agent_hub.operations.jobs.settle_lagging`).
- The work of a signal runs after the commit on the notification worker: it looks without a lock, refreshes only the records that would change, each in its own transaction, and waits at most 80 ms for the audit lock; a lock held longer hands the rest to `attention.recheck`, which is woken a second later.
- The job `attention.recheck` is the safety net for a signal that was lost or whose work met a held lock: it logs every record it still had to correct (`corrected`), and it lets no failing task hold back another.
  A record that time alone moved from one rest to another reason, such as `result_unread` past its bound, is no such correction and is not logged.
  It looks, once a minute, at the records whose next step a device decides, those that go on by themselves or whose device is silent, and derives the ones that would change.
- The job `attention.standstill` derives an open record that has no next step, or one its category and reason never have (`NEXT_STEPS`, beside the derivation): it comes from before this change, or from a hub of the release before during a rolling start.

## Consequences

- A change that adds a reason which names no cause adds it to `UNNAMED_REASONS`; every other reason counts as named.
- A state or category a later change adds gets its next step by the rules above: a category outside `blocked` and `done` that neither works nor asks a person goes on by itself.
- A prompt the hub hands out a second time after its device failed is not seen as waiting; its session starts by itself.
- Of a task with more than ten waiting prompts the ten newest are looked at, and of one with more than fifty open pull requests the fifty oldest.
- A record follows its device, its test and the clock by their signal; a started test whose computer vanishes follows the signal of that computer.

## Not chosen

- A next step computed while the record is served, as `next_action` is: it needs facts that are not in the record, and a computation in the request breaks E-101.
- A rule of its own for what works, beside the task states: two rules for one fact drift apart.
- A figure in `GET /v1/monitoring/overview`: it needs a table, a contract and a view of its own, keeps no history, and a session cannot read it.
- A metric of the hub's metrics file: a session cannot read it, and it names no task.
