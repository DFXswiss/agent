# A session that has no model or no program version any more

Additive: every message that was valid stays valid.

- `api/device-state.response.json`: optional `transition_resets: true`: this hub takes null for `agent_version` and `model_id` of a `session_transition`.
  A hub of this change always sends it.
- `outbox/objects.json#/$defs/body_session_transition`, every variant: `agent_version` and `model_id` may be null: the session has none any more.
  A field left out means unchanged, as before.

The hub then stores null for the session's `model_id` or `agent_version`.
What the conversation began on (`bound_model_id`) never changes after the first report.

An older hub refuses the whole object with a null, so a runner sends null only while the newest device state names `transition_resets`.
An older runner ignores the field and never sends null.
Roll-out: hub first.

Fixtures: `session_transition/valid/reset-model-and-version.json`, `session_transition/invalid/access-null.json`, `session_transition/invalid/model-empty.json`, `session_transition/invalid/version-empty.json`, `device-state.response/valid/transition-resets.json`, `device-state.response/invalid/transition-resets-false.json`.
