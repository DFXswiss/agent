# TASK-SESSION-FACTS – contract changes

The hub computes the facts of tasks and sessions the clients show and serves them once (KONZEPT E-58, owner's
decision of 2026-12-04: "Kann nicht sein, dass irgendwas im Frontend berechnet wird, was ins Backend gehört").
The web
client and the agent tool show these fields and compute none of them (`agent_hub.sessions.rows`).
Additive except for
`interrupted_at` (below).
Nothing is stored: every field is computed when a row is read, so no stored value follows an
old formula.

## `task_row` (every task answer and the live frame `task`)
- `last_change_at`: `last_activity_at` or `state_at`, whichever is later (the tab "Details").
- `runtime_ms`, `runtime_since`: the runtime from `created_at` to `closed_at`.
  A closed task carries the whole runtime
  in `runtime_ms`; an open one carries `runtime_ms` null and its start in `runtime_since` (the client's clock counts
  `now - runtime_since`); a closed task without `closed_at` carries both null and shows no runtime.
- `actions`: what may be done to the task by its state - none when closed; else `close`, `rename_agent`,
  `set_identity`, `set_modes`, `set_profile` unless it is an analysis task or holds the built-in `orchestrator`
  (ADR-320 section 3: that profile never changes; develop's web client had decided this from the profile name itself),
  and `start_agent` while it has no main session.
  The client still offers an action only to a person whose write right it verified itself (zero trust).

## `session_row` (every session answer and the live frame `session`)
- `running`: the session has not ended (not `stopped`, `failed`).
  The web client's "Make this session my main
  orchestrator" asks the hub only for a running session (it replaces the client's own set `working`, `idle`); the hub's
  `GET /v1/sessions/{session}/orchestrator` decides whether the session may become it and refuses a `starting` or
  `suspended` one (`not_running`), so the client reads it again whenever the session's state changes.
- `controls`: `interrupt` while `working`, `stop` until it begins to end (`stopping`, `stopped`, `failed`) - the
  actions of `POST /v1/sessions/{session}/control`.
- `runtime_ms`, `runtime_since`: the runtime from `first_working_at` (else `created_at`) to `ended_at`; an ended session
  carries it in `runtime_ms`, a session whose clock runs (not ended, not `suspended`) its start in `runtime_since`, a
  `suspended` one neither.
- `effective_profile`: the rights profile the session works with (`agent_hub.profiles.store.effective_many`, one
  query for all rows of an answer; ADR-094 section 1), null without any.
  It replaces the client's walk over the loaded
  parents, which was wrong while an ancestor was not loaded.
  A change of the task's profile sends the `session` frame
  of every session of the task with its new `effective_profile`.
- `interrupted_at` (changed): null once the session ended.
  Before, an ended session kept it and every client had to
  ignore it; the stored column keeps its value (the audit and the failover read it), only the row form changed.

## API `GET /v1/tasks/{task}`
- New `model_switch` (null without one): the task's newest audit row `session.model_switched` with `at`, `session_id`
  and its detail (ADR-081 section 5).
  It replaces the client's read of the organization's audit.

## API `GET /v1/sessions/{session}`
- New `device_online` (null without a device): whether the session's device is online now (the hub's presence, as
  `online` of `GET /v1/orgs/{org}/devices`).
  It replaces the agent tool's read of the whole device list.

## Fixtures
- `task-get.response/valid/facts.json` (also the shared fixture of web client and agent tool,
  `tests/platform/hub/tasks/test_facts.py`), `invalid/action-unknown.json`, `invalid/control-unknown.json`,
  `invalid/running-not-boolean.json`, `invalid/runtime-negative.json`, `invalid/model-switch-cause.json`.
- `session-get.response/valid/facts.json`, `invalid/device-online-not-boolean.json`.
- The rule that an ended session carries `interrupted_at` null cannot be written with the keywords the contracts allow
  (`tests/platform/contracts/harness.py`: no `if`/`then`, and every object with `properties` is closed); the hub test
  `test_an_ended_session_is_no_longer_interrupted` refuses the old form instead.
