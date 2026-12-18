# DFX-WORK-STATES – the five task states of the design DFX Work, counted by the hub

Additive contract changes (ADR-027 section 3).
The web client's design DFX Work shows every task in one of five states, in this order: "Waiting for merge", "Waiting", "Running", "No agent" and "Finished".
Rule E-58 of the owner: the hub derives and counts them, and the client shows them.

## The five states (`agent_hub.attention.derive.work_state_of`)

Every attention record lies in exactly one state, read from facts the record already carries:

- `merge`: the situation `merge` (`needs_decision/merge`: an idle task whose own pull request is neither merged nor closed, HOT-53).
- `waiting`: every other record of the overview `waiting` (`needs_decision`: a person must answer, approve or decide).
- `working`: the overview `working` (an agent works, or its start waits for a place and goes on by itself).
- `noagent`: the overview `no_agent` (`blocked`, `done/idle`, `done/unstarted`: no agent works and nobody is asked, the task is not closed).
- `done`: a closed task (`done/closed`).

## API (`api/objects.json`)

- `attention_row` adds the optional `work_state` (`merge`, `waiting`, `working`, `noagent`, `done`; null for a category the hub does not know), derived on every read like the other served fields.
  A hub of this change always sends it.
- `task_counts` (`GET /v1/orgs/{org}/tasks/counts`, `GET /v1/me/tasks/counts`) adds the optional `by_work_state {merge, waiting, working, noagent, done}`, matching every filter but the overview and the situation, as `by_situation`.
- `task_counts` adds the optional `done_today`: the part of `done` closed at or after the start of the reader's day in the request's `tz`, UTC without one (`agent_hub.tasks.days`); a closed task's record `since` is its close.
  A hub of this change always sends both.

## Fixtures

- `api/orgs-tasks-counts.response/valid/work-states.json`, `api/me-tasks-counts.response/valid/work-states.json`: the counters with both fields.
- `api/orgs-tasks-counts.response/invalid/work-state-unknown.json`: a state the contract does not name is refused.
- `api/orgs-attention.response/valid/agent-states.json`: every record names its `work_state`.

## Rollout

The fields are optional: a client of this change shows no state figure ("–") for an answer of an older hub without them and derives none.
