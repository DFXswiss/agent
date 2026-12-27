# DFX-WORK-STATES – the five task states of the design DFX Work, counted by the hub

Additive contract changes (ADR-027 section 3).
The web client's design DFX Work shows every task in one of five states, in this order: "Waiting for merge", "Waiting", "Running", "No agent" and "Finished".
Rule E-58 of the owner: the hub derives and counts them, and the client shows them.

## The five states (`agent_hub.attention.derive.work_state_of`)

Every attention record lies in exactly one state, read from facts the record already carries:

- `merge`: the situation `merge` (`needs_decision/merge`: an idle task whose own open pull requests all lack only a person's merge, [PULL-LACKS.md](PULL-LACKS.md)).
- `waiting`: every other record of the overview `waiting` (`needs_decision`: a person must answer, approve or decide).
- `working`: the overview `working` (an agent works, or its start waits for a place and goes on by itself).
- `noagent`: the overview `no_agent` (`blocked`, `done/idle`, `done/unstarted`, `done/pull_*` of [PULL-LACKS.md](PULL-LACKS.md): no agent works and nobody is asked, the task is not closed).
- `done`: a closed task (`done/closed`).

## API (`api/objects.json`)

- `attention_row` adds the optional `work_state` (`merge`, `waiting`, `working`, `noagent`, `done`; null for a category the hub does not know), derived on every read like the other served fields.
  A hub of this change always sends it.
- `task_counts` (`GET /v1/orgs/{org}/tasks/counts`, `GET /v1/me/tasks/counts`) adds the optional `by_work_state {merge, waiting, working, noagent, done}`, matching every filter but the overview and the situation, as `by_situation`.
- `task_counts` adds the optional `done_today`: the part of `done` closed at or after the start of the reader's day in the request's `tz`, UTC without one (`agent_hub.tasks.days`); a closed task's record `since` is its close.
  A hub of this change always sends both.
- `api/workgroup-tasks.request.json`, `api/orgs-tasks-counts.request.json` and `api/me-tasks-counts.request.json` add the optional query parameter `work_state` (one of the five states): the list keeps, and the counters count, only the tasks of that state (`agent_hub.attention.read.work_state_clause`, the same records `work_state_of` gives it).
  `by_overview`, `by_situation` and `by_work_state` ignore it, as they ignore `overview` and `situation`; another value is `400 request_invalid` `/work_state`.
  A hub before this change refuses the parameter like an unknown one.
- `task_count_people` (`people` of both counters routes with `people=1`) adds the optional `by_work_state {merge, waiting, working, noagent, done}` to every entry: the person's tasks that `open` counts, per state, with the mapping of `by_work_state` (`agent_hub.tasks.people`, the records `work_state_of` gives each state).
  A task without an attention record yet counts in none, so the five add up to `open` at most.
  The page "Members" reads Open, Waiting and Running per person from it and from `open`.
  A hub of this change always sends it.
- `api/workgroup-tasks.request.json` adds the optional query parameter `done_today`, a time zone in the form of `tz` (`UTC`, `Europe/Zurich`): the list keeps only the closed tasks whose record entered `done/closed` at or after the start of the reader's day in that zone (`agent_hub.tasks.read.DONE_SINCE_SQL`).
  These are exactly the tasks `done_today` of the counters counts for a request in the same zone (`UTC` for a counters request without `tz`), so the tile "Finished today" opens the tasks it counts.
  The parameter is the zone itself, not a flag beside `tz`: `tz` is a parameter only while the feature `work_management` is on, the counters' `done_today` is counted also while it is off (in UTC then).
  Another value is `400 request_invalid` `/done_today`; a hub before this change refuses the parameter like an unknown one.

## Fixtures

- `api/workgroup-tasks.request/valid/work-state-waiting.json`, `api/orgs-tasks-counts.request/valid/work-state.json`, `api/me-tasks-counts.request/valid/work-state.json` and an `invalid/unknown-work-state.json` of each: the filter and a value the contract does not name.

- `api/orgs-tasks-counts.response/valid/work-states.json`, `api/me-tasks-counts.response/valid/work-states.json`: the counters with both fields.
- `api/orgs-tasks-counts.response/invalid/work-state-unknown.json`: a state the contract does not name is refused.
- `api/orgs-attention.response/valid/agent-states.json`: every record names its `work_state`.
- `api/orgs-tasks-counts.response/valid/people-work-states.json`, `api/me-tasks-counts.response/valid/people-work-states.json`: the people with their states; `api/orgs-tasks-counts.response/invalid/people-work-state-missing.json`: an entry's `by_work_state` without all five states is refused.
- `api/workgroup-tasks.request/valid/done-today.json` and `invalid/done-today-flag.json`: the list of "Finished today" in a zone, and a value that is no zone.

## Rollout

The fields are optional: a client of this change shows no state figure ("–") for an answer of an older hub without them and derives none.
