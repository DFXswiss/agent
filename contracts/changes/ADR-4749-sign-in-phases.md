# ADR-4749 – the sign-in of a mailbox and of a Telegram account in phases through a device

The decision is [ADR-4749](../../docs/platform/adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md), its amendment of 2027-01-02.

## Added

- Contract: `requests/mailbox.signin.request.json`, `requests/mailbox.signin.response.json`, `common.json#/$defs/request_kind`, `common.json#/$defs/stored_request_kind`
  - The device request `mailbox.signin`: the root names the owner's client at the provider and the provider's addresses and is answered with `{step: "authorize", url}`.
  - Its follow-up carries the address the provider redirected to and is answered with `{step: "done", refresh_token, client, mailbox}` or `{step: "failed", code, reason?}`.
- Contract: `requests/telegram.signin.request.json`, `requests/telegram.signin.response.json`
  - The device request `telegram.signin`: the root carries `api_id`, `api_hash` and the phone number and is answered with `{step: "code"}`.
  - Its follow-ups carry the code and, where the account has one, the two-step password; the answers are `{step: "password"}`, `{step: "done", fields, item}` with the session, or `{step: "failed", code, reason?}`.
- Both responses: the optional `reason` beside the `failure_code` of a `failed` answer, a closed list per kind.
- Fixtures: `fixtures/requests/mailbox.signin.request`, `fixtures/requests/mailbox.signin.response`, `fixtures/requests/telegram.signin.request`, `fixtures/requests/telegram.signin.response`.

## Changed

- `POST /v1/device-requests`: a request or a follow-up of the two kinds is taken only from the person's own session or the person's own agent with active full access, else `403 forbidden`; nothing is stored.
  The check runs inside the transaction of the request, after its rows are locked.

## Data

- Hub migration `20270102140000_signin_requests`: the two kinds in the check of `hub.device_request`; no row changes.

## Compatibility

- Every body of both kinds is sealed to the device or to the requester; the hub reads the kind alone.
- An older runner has no handler for the kinds and answers `failed` with `upstream_error`; nothing is signed in.
- An older hub refuses the kinds with `400`; nothing is stored.
- An older agent tool sends neither kind; `mailbox signin` and `vault telegram` in one process stay as they are.
- No device feature is added: the largest announcement stays as it is.
- The runner version rises by the raise file `runner_raises/PR-5663.json`, kind `rule`; `MINIMUM` stays.
