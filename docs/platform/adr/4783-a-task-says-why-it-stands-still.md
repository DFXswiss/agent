# ADR-4783: A task says why it stands still and what the hub does next, and the hub counts the standstills without a reason

Status: Proposed (2026-12-31).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (the attention record gets a stored next step of the hub).

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101) (stored state), [E-105](../KONZEPT.md#e-105) (pushed), [E-106](../KONZEPT.md#e-106) (a wait is not work)
- Deviates from DESIGN.md: no
- Summary: The attention record of an open task keeps, beside its reason and its beginning, what the hub does next with the task, and the task page and the CLI show all three from that one record.
  A background job writes one audit row per standstill of a task with open work, which says whether the record names a reason.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The record had a reason, a beginning and the next step a person may take (`next_action`), but it never said what the hub itself does next.
- The card "Agent" of a task showed the state word and the reason, not since when, and it left out a reason it had no words for.
- Nobody could count how often a task with open work rests without a named reason.

## Decision

### 1. The next step of the hub is stored

- `agent_hub.attention.derive.hub_next` derives it with the record, and `hub.task_attention.hub_next` keeps it; the API, the stream frame `attention`, the page and the CLI read it.
- It follows the facts, the category and the state word, not a list of the reasons (only `quota_choice` and `pull_hub_merge` are named), so a reason a later change adds has a next step without a change here.

| Value | When | Meaning |
| --- | --- | --- |
| `person` | the record is of the category `needs_decision`, or of `blocked` and nothing moves the task on | a person has the next step |
| `continues` | nothing of the task works, and a known time, a pause, a start or the scheduler moves it on | the task goes on by itself |
| `works` | the category is `working`, and it is no wait or a turn runs meanwhile | nothing stands still |
| `merges` | every open pull request only waits for the hub's merge | the hub merges it |
| `watches_pull` | the task rests and has an open pull request of its own | the hub keeps reading it and derives the record again when it changes |
| `nothing` | everything else | the hub starts nothing by itself |
| `unknown` | an open record written before this change, or a state nobody knows | not derived yet, or not known |

- A closed task has none.
- `needs_decision/quota_choice` says `continues`: its owner may choose DFX access, and without a choice the task goes on when the quota is back.
- A pause or a start is a record whose state word is `paused` or `starting`.
- A stuck task (`blocked`) with an open pull request says `person`, not `watches_pull`: the open pull request must not hide that somebody has to act.
- A pull request the hub knows as merged or closed is not open, also while its link is not ended yet.
- `watches_pull` promises no wake: whether the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) wakes the task depends on the repository and its rules.
- An open record without a next step is derived once by the job `attention.standstill`; until then it says `unknown`.
  The same job derives a record again whose next step contradicts its category, which a hub of the release before leaves behind during a rolling start.
- A wait inside `working` (`github_wait`, `model_retry`) has the state word `paused` while nothing works and `working` while a turn runs, by the stored next step; `since` begins again with the wait and with the work after it, and `seq` stays.

### 2. The display

- The card "Agent" shows, for an open task no agent works on, since when it stands and what the hub does next, below the state line with the reason.
- A reason the page has no words for reads "Reason unknown"; the page never shows a code.
- `task show` and `task wait` name `agent_reason`, `agent_since`, `wait_until` and `hub_next`; the lists carry `hub_next` with the record.
- `diagnose --task` and the window of a task answer from the same `hub_next`; only `works` is `task_running` and healthy.

### 3. The count

- The job `attention.standstill` runs every minute, outside every request.
- A standstill is a record of an open task whose next step is not `works` and which is ten minutes old, while the task has open work: an open pull request of its own, an open to-do, an open obligation of a merge, or a prompt without a turn for ten minutes.
- A wait for a place, for GitHub's quota or for a continuation counts too, as named; an open question or step whose task works meanwhile does not.
- A withdrawn prompt is no open work; a prompt sent during a turn is, until a later turn begins, and so is one the agent's program refused.
- The search holds no lock; what it found is read again by its keys under the audit lock, for which the job waits only briefly.
- Each is counted once, as the audit row `task.standstill {reason, named, open, stood_s}` of the task.
- `named` is false for the reasons that say that a task rests but not why (`UNNAMED_REASONS`: `idle`, `pull_late_silent`, `pull_undecided`, `pull_unread`); the target is that no such row is written.
- The rows with `named` true are the other standstills; they show that the count runs.
- They are read with `list_audit` and the action `task.standstill`, as the counts of ADR-1517 are.

## Consequences

- A change that adds a reason which names no cause adds it to `UNNAMED_REASONS`; every other reason counts as named.
- `since` is the beginning of the present record: a task whose record changes between two reasons without a cause within ten minutes is counted only when one of them lasts.
- A task the hub stores as working while nothing of it runs is not found here: a test that waits for its VM, a subagent that is only requested, a device that is silent.
  That is the state table of the code pull request of E-106 (#4759); the states it adds get their next step by the rules above.
- `nothing` stands also while a prompt waits that no turn has taken, and in the minutes before the hub closes a finished task; the words of the page hold in both cases.
- `since` of a resting task is the beginning of its present reason, not of its rest.

## Not chosen

- A next step computed while the record is served, as `next_action` is: it needs facts that are not in the record, and a computation in the request breaks E-101.
- A figure in `GET /v1/monitoring/overview`: it needs a table, a contract and a view of its own, keeps no history, and a session cannot read it.
- A metric of the hub's metrics file: a session cannot read it, and it names no task.
