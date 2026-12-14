# The direct access path of the second agent program – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: the owner decision of 2026-12-14,
recorded as amendments of ADR-1027 and ADR-538 (PR-0): the second agent program (`codex-app-server`, provider family
`openai`) runs exactly like the first, and its credentials are handled exactly like the first program's - owner records
under the owner's `CK` (`openai_api_key`, `openai_subscription`; the hub's side is PR-A/B) and the dual path: the relay
form where the hub names `relay` and the guest takes it, otherwise the direct form provisioned by the runner.
The
subscription token never enters the program's sandbox (the security exception of the first program's OAuth token,
kept): the guest gateway injects it.

## `guest/session-credential.request.json`

- The direct form gains the optional `wire` (enum `openai-responses`): a provisioning of the second program's family
  names its program wire.
  The guest forwards such a credential only on that program's route (`/model/openai/v1/
  responses`, `agent_guest.relay_gateway`) and never on the first program's (`agent_guest.gateway`); a plaintext body
  whose `wire` is not the one of the session's program is `400 request_invalid` with the pointer `/wire`
  (`agent_guest.relay.refuse_plaintext`).
  A body without `wire` is the first program's, as before.
- The subscription of that family carries the login's account in `extra_headers` (`chatgpt-account-id`), the header
  the pinned program sends with such a login (openai/codex tag `rust-v0.166.0`,
  `codex-rs/model-provider/src/bearer_auth_provider.rs` lines 34-50).
  Its upstream is the program's backend for a
  login (`https://chatgpt.com/backend-api/codex`, runner setting `MODEL_UPSTREAM_OPENAI_SUBSCRIPTION`), to which the
  gateway sends the program's `/v1/responses` as `/responses` (`codex-rs/codex-api/src/endpoint/responses.rs` line 67);
  the API key's upstream is `MODEL_UPSTREAM_OPENAI` (default `https://api.openai.com`, the relay's default).
- Fixtures: `valid/program-api-key.json`, `valid/program-subscription.json`, `invalid/wire-unknown.json`.

## Device request `model.login` on the runner

- `model.login {kind: "openai_subscription"}` is answered like `claude.login` by the device the hub sends it to (the
  central executor where one exists, else a runner device): the program's device-code login (`codex login
  --device-auth`, runner setting `OPENAI_LOGIN_ARGV`) answers `authorize {url, user_code}`, and its result is stored as
  the owner's `openai_subscription` record under `CK` (`PUT /v1/device/credentials/{owner}/openai_subscription` with the
  request) - `{token, refresh_token, account_id, expires_at, kind: "oauth_login"}`.
  No change of
  `requests/model.login.request.json` or its responses.
  `model.login {kind: "google_subscription"}` stays the central
  executor's (`agent_runner.central_models.handlers`).

## Renewal of the subscription login (no contract change on this side)

- One renewing party, as for the first program's further subscriptions (ADR-092 section 2): the device the hub names
  for the owner in `quota_poll_owners` renews the owner's `openai_subscription` before its access token expires at the
  program's token endpoint (`OPENAI_TOKEN_URL`) with the program's client ID; the provider rotates the refresh token, so
  the new body is written as the next record version (`PUT /v1/device/credentials/{owner}/openai_subscription` with
  `renewal: true` instead of a `request_id`).
  That write needs the hub's acceptance of a renewal by the measuring device
  (PR-A/B); until the hub takes it, the renewal is refused and logged, and the login expires as before.

## Compatibility

Runner and guest of this change first: without the hub's records and orders (PR-A/B) the hub orders no direct access
of the family, and nothing changes.
An older guest refuses the field `wire` (closed object) and so never takes a
credential of the second program's family in the direct form.
