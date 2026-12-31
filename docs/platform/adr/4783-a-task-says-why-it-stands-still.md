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
- It follows the facts and the state word, never a list of reasons, so a reason a later change adds has a next step without a change here.

| Value | When | Meaning |
| --- | --- | --- |
| `person` | the record is of the category `needs_decision`, or it offers a person a step and no pull request is open | a person has the next step |
| `continues` | a time is known, or the state word is `paused` or `starting`, or the scheduler still places the task | the task goes on by itself |
| `works` | the state word is `working` | nothing stands still |
| `merges` | every open pull request only waits for the hub's merge | the hub merges it |
| `watches_pull` | the task has an open pull request of its own | the hub keeps reading it and derives the record again when it changes |
| `nothing` | everything else | the hub starts nothing by itself |
| `unknown` | an open record written before this change | not derived yet |

- A closed task has none.
- `watches_pull` promises no wake: whether the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) wakes the task depends on the repository and its rules.
- An open record without a next step is derived once by the job `attention.standstill`; until then it says `unknown`.

### 2. The display

- The card "Agent" shows, for an open task no agent works on, since when it stands and what the hub does next, below the state line with the reason.
- A reason the page has no words for reads "Reason unknown"; the page never shows a code.
- `task show` and `task wait` name `agent_reason`, `agent_since`, `wait_until` and `hub_next`; the lists carry `hub_next` with the record.

### 3. The count

- The job `attention.standstill` runs every minute, outside every request.
- A standstill is a record of an open task that names no work and is ten minutes old, while the task has open work: an open pull request of its own, an open to-do, an open obligation of a merge, or a prompt without a turn for ten minutes.
- Each is counted once, as the audit row `task.standstill {reason, named, open, stood_s}` of the task.
- `named` is false for the reasons that say that a task rests but not why (`UNNAMED_REASONS`: `idle`, `pull_late_silent`, `pull_undecided`, `pull_unread`); the target is that no such row is written.
- The rows with `named` true are the other standstills; they show that the count runs.
- They are read with `list_audit` and the action `task.standstill`, as the counts of ADR-1517 are.

## Consequences

- A change that adds a reason which names no cause adds it to `UNNAMED_REASONS`; every other reason counts as named.
- `since` is the beginning of the present record: a task whose record changes between two reasons without a cause within ten minutes is counted only when one of them lasts.
- A task the hub stores as working while nothing of it runs is not found here; that is the state table of the code pull request of E-106.

## Not chosen

- A next step computed while the record is served, as `next_action` is: it needs facts that are not in the record, and a computation in the request breaks E-101.
- A figure in `GET /v1/monitoring/overview`: it needs a table, a contract and a view of its own, keeps no history, and a session cannot read it.
- A metric of the hub's metrics file: a session cannot read it, and it names no task.
