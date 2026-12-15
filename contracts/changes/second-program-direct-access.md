# The direct access path of the second agent program – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: the owner decision of 2026-12-14,
recorded as amendments of ADR-1027 and ADR-538 (PR-0): the second agent program (`codex-app-server`, provider family
`openai`) runs exactly like the first, and its credentials are handled exactly like the first program's - owner records
under the owner's `CK` (`openai_api_key`, `openai_subscription`; the hub's side is #1071) and the dual path: the relay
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
  login (`https://chatgpt.com/backend-api/codex`, fixed in the runner's code: `config.PROGRAM_SUBSCRIPTION_UPSTREAM`),
  to which the gateway sends the program's `/v1/responses` as `/responses` (`codex-rs/codex-api/src/endpoint/
  responses.rs` line 67); the API key's upstream is `https://api.openai.com` (`config.PROGRAM_API_UPSTREAM`, the
  relay's default).
  Neither is a device setting (REVIEW.md, "A device decides nothing (E-76)").
- Fixtures: `valid/program-api-key.json`, `valid/program-subscription.json`, `invalid/wire-unknown.json`.

## Device request `program.login` on the runner

- The request kind `program.login` (body `{kind: "openai_subscription"}`) and its contract
  (`requests/program.login.request.json`, its responses and fixtures) come from the hub's pull request #1071; this
  change is the runner's handler of it (`agent_runner.login.program_login`, registered in `login/requests.py`).
- `program.login` is answered like `claude.login` by the device the hub sends it to (the central executor where one
  exists, else a runner device), on the devices where the first program's login runs (it announces the device feature
  `login.program` only together with `subscriptions`; a stripped device neither), a central executor too: the
  program's device-code login (`codex
  login --device-auth` of the pinned build the installation puts at `<payload>/host/bin/codex`, an absolute path fixed
  in the code, `config.PROGRAM_LOGIN_ARGV`, no device setting) answers `authorize {url, user_code}`, and its result is
  stored as the owner's `openai_subscription` record under `CK` (`PUT /v1/device/credentials/{owner}/openai_subscription`
  with the request) - `{token, refresh_token, account_id, expires_at, kind: "oauth_login"}`.
  Never the central store, which answers `404` for this kind.
  Any other body fails `upstream_error` before the program starts.
- `model.login` is only the central executor's (`agent_runner.central_models.handlers`, the held relay-only family);
  the runner's login area no longer registers it.
  No change of `requests/model.login.request.json` or its responses.

## Renewal of the subscription login (`api/device-credential-put.request.json`, `api/device-state.response.json`)

- One renewing party, as for the first program's further subscriptions (ADR-092 section 2): the device the hub names
  for the owner in `quota_poll_owners` renews the owner's `openai_subscription` before its access token expires at the
  program's token endpoint (`https://auth.openai.com/oauth/token`, fixed in the code: `config.PROGRAM_TOKEN_URL`, no
  device setting) with the program's client ID.
- The provider rotates the refresh token, so the runner seals the next record version and keeps it in
  `runner.credential_renewal` (migration `20261214101500_credential_renewal`, built like
  `runner.subscription_renewal`) before it writes it; after a `version_conflict` it merges the new tokens into the
  current record only while that record still holds the refresh token the renewal replaced, else a newer login won and
  the row goes (`quota.program_renewal`, the steps of `quota.renewal`).
- `PUT /v1/device/credentials/{owner}/{kind}` gains the optional `renewal` (`const true`); the body carries exactly one
  of `request_id` and `renewal` (`oneOf`), so every body that was valid stays valid and a body without either stays
  invalid (fixture `invalid/without-request.json`).
  The schema file is the hub side's, byte-identical in both pull requests; its change document is
  `contracts/changes/ADR-1027-second-program-credentials.md` (#1071); this document describes the runner's side of it.
  It is the first program's renewal write on `/v1/device/subscriptions/{id}` (a body without `request_id`) with the one
  field this endpoint needs.
  Fixtures: `valid/renewal.json`, `invalid/renewal-and-request.json`, `invalid/renewal-false.json`.
- What the hub must accept (#1071): `renewal: true` only for kind `openai_subscription`, only from the device it
  names for the owner in `quota_poll_owners` (else `403 forbidden`), with the usual checks of the record (author this
  device, eligible for the owner's `CK`, header kind and owner) and of `expected_version` (`409 version_conflict`);
  and it announces it with `subscriptions.api` 7 in the device state.
- The runner asks the provider to rotate only towards a hub with `subscriptions.api >= 7`: without the write path no
  token is ever rotated.

## Compatibility

The hub's side (#1071) is merged; the hub orders a direct access of the family only for sessions of the second program,
which its switch `multi_agent` gates, so nothing changes for the first program.
The record kinds `openai_api_key` and `openai_subscription` are in the closed list of credential kinds since #1071 (the
spec, `common.json#/$defs/credential_kind`, the hub's records and the crypto copy of both sides,
`agent_runner.crypto.credential.KINDS`), so the runner opens, provisions and renews them like the first program's
records; this change adds no kind.
An older guest refuses the field `wire` (closed object) and so never takes a
credential of the second program's family in the direct form.
