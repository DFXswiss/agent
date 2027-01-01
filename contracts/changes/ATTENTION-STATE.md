# ATTENTION-STATE – contract changes (the hub serves the agent state, situation and next step of a task)

Decision: owner's decision of 2026-12-04 ("Kann nicht sein, dass irgendwas im Frontend berechnet wird, was ins Backend
gehört."), ADR-076 section 9.
What a client shows of an attention record is computed once, by the hub
(`agent_hub.attention.derive.served`), and the web client and `agent-platform` compute none of it.

## API (`api/objects.json`)
- `attention_row` adds six required fields, derived on every read from the stored category and reason (nothing of them
  stored).
  One kind of old record differs: a `done/idle` record of a task that never had a session, written before
  HOT-53 (#404).
  The web client read it as `none` and the hub serves `result` for it, but only until `attention.recheck`
  re-derives it as `done/unstarted` (`none`, situation `todo`).
  That job has done so since the release of HOT-53, once
  per record.
  Every other record reads with the same values.
  The six fields are:
  - `agent_state`: the one state word of the task (`working`, `result`, `question`, `merge`, `assigned`, `starting`,
    `failed`, `paused`, `closed`, `none`; 06-web.md section 4.0);
  - `since_kind`: the words of its "since" line (`working`, `done`, `needs_decision`, `starting`, `blocked`, `paused`,
    `none`);
  - `overview` (`working`, `waiting`, `no_agent`) and `situation` (`answer`, `person`, `merge`, `decision`, `stuck`,
    `paused`, `result`, `todo`, `working`) of an open task, null for a closed one;
  - `next_action`: the next step a person may take (`answer`, `approve`, `connect`, `assign`, `model`, `continue`,
    `consent`, `automatic`, `retry`; null: none but opening the task);
  - `waits_for`: the person the record waits for (the filter `mine`; null for an assignment without a person).
- `task_row` adds the optional `waiting_action` (`assign`, `automatic`): the step of a task that waits for a place to
  run, absent for every other task, and the optional `attention` (`attention_row` or null), sent in the rows of
  `GET /v1/workgroups/{wg}/tasks`.
- The `attention` frame (`ws/sse/attention.json`) carries the new form; `PUT /v1/tasks/{task}/placement` sends it again
  (the next step of `blocked/device_failed` depends on the chosen device).

## Fixtures
- `api/orgs-attention.response/valid/agent-states.json`: every state word with written-out values, the one fixture
  the hub (`tests/platform/hub/attention/test_served.py`), the web client (`web/tests/ui/agent-states.test.tsx`) and the
  tool (`tests/platform/tool/test_attention.py`) check.
- The old form without the derived fields is refused: `api/orgs-attention.response/invalid/attention-without-derived-
  fields.json`, `ws/sse/attention/invalid/without-agent-state.json`.

## Rollout
The hub and the web client are released together; the web client refuses a record without the new fields (it never
derives them).
`agent-platform` prints null for a field an older hub does not send.

> Changed by [E-78-A.md](E-78-A.md) (rule E-78, pull request #960): `blocked/device_failed` offers no `automatic`
> any more, and nothing of the record depends on the task's chosen device.

> Extended by [PULL-LACKS.md](PULL-LACKS.md): `agent_state`, `since_kind` and `situation` add the word `pull`.

> Extended by [ADR-1517.md](ADR-1517.md): `agent_state` and `since_kind` add the word `unknown`.

> Extended by [ADR-4681-session-rest.md](ADR-4681-session-rest.md): more reasons have the word `unknown`.
