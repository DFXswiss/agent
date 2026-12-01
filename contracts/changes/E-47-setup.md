# E-47 – local sessions without an execution device (ADR-308 second revision) and the fixes of the first setup

- `api/tasks-create.request.json` `local_session`: only the `task.meta` event and **no placement** (before:
  `placement.device_id`); fixture `tasks-create.request/valid/local.json` without placement. A client of the first
  version that still names a device is refused (`400 request_invalid`, pointer `/local`).
- `api/session-local.{request,response}.json`, `api/INDEX.json`: `POST /v1/sessions/{session}/local` (`task:write`)
  `{state: working|stopped|failed, reason?}` → `{state, control: interrupt|stop|null}`: the state and the heartbeat of a
  local session from its starter's agent (the agent tool's `local bridge`).
- `api/device-state.response.json`: the section `local_sessions` is removed (a local session runs on no device; a
  runner of the first version reads its absence as none).
- `enums/event-kinds.json` and `events/kinds.json`: `session.output`, `session.tool` and `session.status` also from a
  user (an agent: as its user) with the new right `local_session_starter` (wg write; at the hub the session is local and
  `acting(author)` is its `triggered_by`, E7). Hub, runner and web carry the same rule.
- `enums/session-failure-reasons.json`, `common.json`: `local_unreachable` (no call of a local session's starter's agent
  for 10 minutes).
- `events/objects.json` `body_session_input.text`: a `pattern` that refuses control characters other than line break
  and tab (C0, DEL, C1): an ESC, a carriage return or the end of a bracketed paste (`ESC [201~`) would act as keys in
  the tmux session; the message is text only (KONZEPT E-46). New invalid fixture
  `session.input/invalid/text-control-characters.json`.
- No new field for a local session that does not take: it fails with `agent_start_failed`; its `session.status`
  carries `details {local: "not_adopted", cause}` (the open `details` object of `body_session_status`), which the web
  shows as its own text.
