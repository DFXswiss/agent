# AUTH-01 – one account model (rule E-55, ADR-563): the plan of the contract changes

No contract changes in this package: it specifies the one account model (`docs/platform/adr/563-one-account-model.md`)
and announces what the packages AUTH-02 … AUTH-08 change.
Each of them writes its own note here with its schemas.

- Vectors (AUTH-02, AUTH-05): `vectors/opaque.json`, `vectors/access-key.json`, `vectors/method.json`,
  `vectors/strength.json` (04-crypto.md sections 4.16–4.18 and 10).
- API (AUTH-03 … AUTH-06; 03-api.md section 4.1a): `password-register-begin|finish`, `password-login-begin|finish`,
  `email-verify`, `email-resend`, `keys-register`, `keys-login-begin|finish`, `passphrase-register-begin|finish`,
  `passphrase-unlock-begin|finish`, `me-proof-begin`, `me-methods-password-begin|finish`, `me-methods-key`,
  `me-methods-delete`, `me-bundles-get`; changed: `me` (`methods`, `passkeys` kept for one release), `me-bundles-put`
  (every slot, `method_sig`, the proof), `passkeys-register-finish` (`method_id`, `recovery.method_sig`), `recovery-finish`
  (optional `session_pub`).
- Deprecated for one release, then `410`: `agent-accounts-create` (replaced by `keys-register`) and
  `me-recovery-begin` (an alias of `me-proof-begin`).
- Error codes: `login_failed`, `handle_invalid`, `handle_taken`, `code_invalid`, `last_method`,
  `fresh_proof_required`; client only: `key_file_invalid`.
- Audit actions: `auth.method_add`, `auth.method_remove`, `auth.email_verify`; `auth.register` and `auth.login` carry
  the method kind and, for a passkey, `decryption: prf|passphrase`; `agent.register` is reworded for the access key
  (AUTH-07).
- Compatibility: additive until AUTH-07.
  Older clients keep the passkey endpoints; an older hub refuses the new
  endpoints with `404` and the new fields with `400 request_invalid`, and the clients then offer the passkey only.
  `method_sig` is required on the write paths of the new methods from AUTH-03 and on the legacy passkey and recovery
  writes only from AUTH-07, which refuses an old form with `409 client_outdated` (04-crypto.md section 4.18).
