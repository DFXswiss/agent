# ADR-4783: A task says why it stands still and what the hub does next, and the hub counts the standstills without a reason

Status: Proposed (2026-12-31).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (the attention record gets a stored next step of the hub; two waits leave the category `working` while nothing works).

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
- A wait for GitHub's quota and the wait for a continuation stood in the category `working`, also while nothing of the task worked.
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
| `works` | the category is `working` and something of the task works now | nothing stands still |
| `merges` | every open pull request only waits for the hub's merge | the hub merges it |
| `watches_pull` | the task rests and has an open pull request of its own | the hub keeps reading it |
| `nothing` | everything else | the hub starts nothing by itself |
| `unknown` | its device is silent, a test the hub cannot see, or a record from before this change | nobody knows |

- A closed task has none.
- Something of the task works while a turn of one of its sessions runs on a device that is not silent, or while an operation of it is machine work that runs: a test whose computer runs it, or an operation that waits for nothing itself.
- An operation whose execution is a wait is no work: a test that waits for its machine, the start of a subagent or of a work VM, a wait for a check or a mail (`agent_hub.attention.store.WAITING_TYPES`).
  While a turn runs beside such an operation the reason is `working` or `subagents`, not `operation`: it names what runs.
- Two reasons of the category `working` name what a task waits for of which nothing works and no device is silent: `test_wait`, a test in the hub's queue for a machine, and `subagent_wait`, a subagent that waits for its start or resumes.
  A task that waits for both names the test.
- A device is silent while it is offline or retired.
  A task that would go on says `unknown` while a device it depends on is silent, since the time the device went silent.
  So does a resting task with an open operation on a silent device: nobody hears its end.
  Only a record that already names who has its pull request keeps `merges` or `person`.
  So does a resting task whose agent's device takes no notice of the hub (`pulls_unheard`, [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 10): its `since` is the beginning of that silence.
- A test the hub places has a ticket (`hub.work_start`) from the moment it queues, so the hub knows whether it waits or runs.
  An executing test without a ticket is carried out by its runner alone: the task says `unknown`, has no `stands_since` and is not counted, since nobody can tell whether it runs.
- `needs_decision/quota_choice` says `continues`: its owner may choose DFX access, and without a choice the task goes on when the quota is back.
- A stuck task (`blocked`) with an open pull request says `person`, not `watches_pull`: the open pull request must not hide that somebody has to act.
- A resting task whose session holds a prompt no turn took yet says `continues`, and so does one whose pull requests all ended while nothing else keeps it open: the job `contexts.pulls_done` books it within its next passes.
- A resting task whose end the hub cannot prove ([ADR-4681](4681-the-hub-closes-delivered-tasks.md)) says `person`, except `result_unread`: the wake for that result may still come, and its bound ends the record, so it says `continues`, or `unknown` while the device of its session is silent.
- A pull request the hub knows as merged or closed is not open, also while its link is not ended yet.
- `watches_pull` promises no wake: whether the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) wakes the task depends on the repository and its rules.

### 2. A wait is a wait

- `github_wait` stands in the category `blocked`, state word `paused`, while nothing of the task works, and in `working`, state word `working`, while something works beside it.
- `model_retry` stands in `blocked` too, and only for a resting task ([ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) section 4): a task of which something works shows that work.
- So the state word, the overview, the lists, the task state and `hub_next` say the same of them.
- They stay quiet: no notification, no event of an orchestrator, and a task that has one is not finished (`agent_hub.attention.derive.QUIET_WAITS`, one set with the wakes of [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md)).
- A task whose agent the hub is waking says `continues`, while the agent's device is silent `unknown`, and `person` once the hub gave up; all three keep the end of the step as their `since`, and `diagnose` names them with their own findings.
- `since` of a wait that ends by itself is the beginning of its own reason, also after another such wait (`queued` to `starting`, `quota_wait` to `urgency_hold`), and what follows it begins with its end.
  Inside `working` `since` begins again when the next step changes, so work is not counted from before a wait; `seq` stays there.
- Between two reasons a person has to act on `since` begins again as well (`question` to `approval`), so it is always the beginning of the reason the record names; another object of the same reason keeps it.
  This changes ADR-076, which kept it there for the order of the lists: such a task takes its place by its present reason, and `stands_since` keeps the beginning of the whole standstill.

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
- `diagnose --task` and the window of a task answer from the same record; of `hub_next` only `works` is `task_running` and healthy, and an agent the hub is waking keeps its healthy finding `task_waking` of ADR-4685.

### 5. The count

- The job `attention.standstill` runs every minute, outside every request.
- It counts an open task of which nothing has worked for ten minutes and which has open work, once per cause (`cause_since`), as the audit row `task.standstill {reason, named, open, stood_s}` of the task.
- `named` is false for the reasons that do not say why a task stands (`UNNAMED_REASONS`); the target is that no such row is written.
  `idle`, `pull_late_silent`, `pull_undecided` and `pull_unread` say only that it rests; `working`, `operation` and `subagents` say that something works while nothing does, for example of a helper whose turn waits for model quota or of an operation that waits for a check.
  A task of which something works has one of these three as well, but it stands nowhere (`stands_since` is null) and is never counted.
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
- A task that waits for a place, a test machine, the start of a subagent, GitHub's quota or a continuation counts as named; one that asks a person while something of it works does not count.
- The search holds no lock and reads the standing records by a partial index; what it found is read again by its key under the audit lock, each task in a short transaction of its own.
  A task that met a held lock comes first in the next pass, which follows within seconds (`agent_hub.jobs.turns`); a task whose step fails is logged and holds back no other.
- One pass derives at most 100 records and counts at most 100 standstills (`PER_PASS`), and the job runs again one second later while some are left: the first pass after a deployment finds every resting task.
  A step that failed does not use up that share, so no task is lost behind failing ones.
- The rows are read with `list_audit` and the action `task.standstill`, as the counts of ADR-1517 are; the rows with `named` true show that the count runs.

### 6. Records nobody writes to

- Some changes write to no task, so the record follows their signal at once ([E-105](../KONZEPT.md#e-105), `agent_hub.attention.signals`).

| Change | Signal |
| --- | --- |
| a placed test begins to queue, begins to run or ends | `run.moved` |
| a device goes away, returns or is retired | `device.presence`, `device.retired` |
| the devices of a workgroup change while a task waits for a place | `log.appended`, `device.retired` |
| the time of a wait passes | `attention.timed`, which wakes the job `attention.waits` |

- `attention.waits` derives the records whose time has passed and begins again when the next one passes, so no wait outlives its time until some later pass.
- The work of a signal runs after the commit on the notification worker: it looks without a lock, refreshes only the records that would change, each in its own transaction, and waits at most 80 ms for the audit lock; a lock held longer hands the rest to `attention.recheck`, which is woken a second later.
- The job `attention.recheck` is only the safety net for a signal that was lost: it logs every record it still had to correct as a lost event (`corrected`), and it lets no failing task hold back another.
  It derives, once a minute, the records whose next step a device decides: those that go on by themselves or whose device is silent, those of a running operation, and those of a working task with a session on a silent device.
  It also derives a record that names a question, a stop or a wait while something works beside it, and one of a standstill whose task has a running operation or a session with a turn: `stands_since` changes there without a write.
- The job `attention.standstill` derives an open record that has no next step, or one its category and reason never have (`NEXT_STEPS`, beside the derivation): it comes from before this change, or from a hub of the release before during a rolling start.

## Consequences

- A change that adds a reason which names no cause adds it to `UNNAMED_REASONS`; every other reason counts as named.
- A task that only waits for a test machine or for the start of a subagent, or whose device is silent, says so with its reason or `hub_next`, `stands_since` and its beginning, but its category, state word and list stay `working`.
  The state table of the code pull request of E-106 (#4759) moves these; both merge in either order, and the states it adds get their next step by the rules above.
- A client of before this change shows a wait in `blocked` with the general words of that category, since it does not know the reason there.
- A prompt the hub hands out a second time after its device failed is not seen as waiting; its session starts by itself.
- Of a task with more than ten waiting prompts the ten newest are looked at, and of one with more than fifty open pull requests the fifty oldest.
- A record follows its device, its test and the clock by their signal; a started test whose computer vanishes follows the signal of that computer.

## Not chosen

- A next step computed while the record is served, as `next_action` is: it needs facts that are not in the record, and a computation in the request breaks E-101.
- The waits left in `working` with another word by `hub_next`: the lists and the counts would still say that the task works.
- A figure in `GET /v1/monitoring/overview`: it needs a table, a contract and a view of its own, keeps no history, and a session cannot read it.
- A metric of the hub's metrics file: a session cannot read it, and it names no task.
