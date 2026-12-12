# PASSKEY-ADD-PROOF – a further passkey needs a fresh passkey assertion (03-api.md section 4.1, 04-crypto.md section 5.6)

Not additive for `register/begin {add:true}`: a client that sends `{add:true}` alone is refused (`403 forbidden`).

- `api/passkeys-register-begin.request.json`: the alternative `{add:true}` requires `assertion`
  (`{ceremony_id, credential_id, authenticator_data, client_data_json, signature}`, the shape of the `assertion` of
  `api/me-bundles-put.request.json`): the assertion of an active passkey of the caller over the challenge of
  `POST /v1/me/recovery/begin` (KOR-01).
  The invitation alternative takes no `assertion`.
  Fixtures
  `invalid/add-without-assertion.json` and `invalid/invitation-with-assertion.json`.
- `audit/auth.recovery.json`: the new `step` `passkey_add` (the passkey proof that opened the addition of a further
  passkey; the row's target is the confirming passkey), fixture `valid/passkey-add.json`; `rotate_begin` is the
  challenge of that proof for either use.
- `api/objects.json` `notification_row.ref` of `agent.account_change`: the new action `passkey_added`
  (`passkey_added::<passkey>`, empty agent field: written for the session that added a further passkey).
  The pattern
  of `ref` already admits it; the `action` of the row's `detail` lists it.
