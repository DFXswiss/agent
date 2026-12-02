# CODEX-TASK-ROUTE – explicit Codex task selection

Additive contract changes. The default task runtime remains `claude-code`; an explicit task may select the single
`codex-app-server` mode only on a permitted online device that announces the exact
`agent.codex-app-server` capability.

- `events/objects.json`: the initial encrypted `task.meta` may bind `agent_kind:"codex-app-server"`.
- `api/tasks-create.request.json`: the authenticated request repeats that one non-default value for hub scheduling.
- `api/me-devices.response.json`: the authenticated device list carries the exact runtime capability token.
- `api/device-state.response.json`: desired sessions may name the pinned runtime; omission is the legacy Claude
  default.
- `api/objects.json`: session rows expose either the legacy default or the one Codex runtime.
- `guest/sessions-create.request.json`: the runner may pass the verified non-default runtime to a capable guest.
- `guest/session-credential.request.json`: unchanged here; the existing `openai_responses` contract remains fixed to
  `https://api.openai.com`, bearer authorization and no extra headers.
- `model-catalog.json`: optional `access.openai_api_key` authorizes exactly the installed Codex model. Missing or null
  default disables the route and remains compatible with older catalogs.

The runner reopens the starter-signed encrypted origin before selecting access. A hub-only field, another owner,
another provider, a task-supplied model, another host, a missing/withdrawn key or a later `task.meta` edit cannot
change or supply the route.
