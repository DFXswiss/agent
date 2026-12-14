# HOT-52 – contract changes (the GitHub wait named to the agent and in the overview)

ADR-027 section 3 (additive).
Decision: ADR-370, addendum "Stage 3".

## MCP (`mcp/objects.json`)
- New `operation_waiting {reason, until, message}`: `reason` `github_quota` (the GitHub account's request quota is used
  up until its reset) or `github_unavailable` (GitHub did not answer properly; checked again at `until`); `message` is
  the platform's own sentence with the time.
- The `pending` variants of `operation_outcome`, `output_request_operation`, `output_get_operation` and
  `output_dfx_debug` add the optional `waiting`.
  The guest's contracts change, so it is the guest change
  `HOT-52-waiting` (`src/agent_guest/contract_changes/HOT-52-waiting.json`, ADR-491); the runner sends `waiting`
  only to a guest with that change (`guest_features.WAITING`).

## Outbox (`outbox/objects.json`)
- `body_session_wait` adds the optional `cause` (`model_quota`, the default, or `github_quota`).
  A runner sends
  `github_quota` only to a hub with `model_fallback.api` 3 or more.

## API
- `device-state.response.json`: `model_fallback.api` 3 - the hub accepts `cause` in `session_wait`.
- `enums/attention.json`: `working/github_wait` (appended).
  `attention_row.wait_until` (unchanged form) is also on
  `github_wait`.
  Clients show an unknown reason with the generic text of its category, so devices and clients update in
  any order.
