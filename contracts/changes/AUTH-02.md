# AUTH-02 – contract changes

ADR-027 section 3 (additive).
Decision: ADR-563 (one account model), crypto core of its work package AUTH-02
(`docs/platform/spec/04-crypto.md` sections 1, 3, 4.1, 4.16-4.18 and 10).
No endpoint, no schema, no migration, no new
error code: the API changes follow with AUTH-03 … AUTH-06 (`contracts/changes/AUTH-01.md`).

## Vectors
New `vectors/opaque.json`, `vectors/access-key.json` and `vectors/method.json` (generator `agent_hub.methods.vectors`,
copied to `agent_runner.crypto.methods.vectors`; consumed by `web/src/core/crypto`):

- `opaque.json` – the OPAQUE profile with fixed randomness (a server setup; a password and a passphrase registration
  and login with the client states, the messages, the record and the session and export keys; the fake answer for an
  unknown identity), the KSF output cross-checked with pyca `Argon2id`, `KEK_pw`, `KEK_pp`, the `password` and
  `passphrase:` slots, `bind_key` and `bind`, and the handle normalisation.
  Negative ops `normalize_handle`,
  `opaque_message`, `client_registration_start`, `client_registration_finish`, `client_login_start`,
  `client_login_finish` (each client step with an empty password and with a lone surrogate; such a password is given
  as `password_utf16`, its UTF-16 code units, because the UTF-8 file cannot hold it), `kek_password`, `kek_passphrase`,
  `open_bundle` (also with a `KEK_pw` derived for another user and a `KEK_pp` derived for another user or another
  credential) and `verify_bind` (one per bound field: ceremony, `session_pub`, session key).
- `access-key.json` – key file, fingerprint, `key.<32 hex>`, the slot `key:<key_id>`, the registration text with its
  three signatures and the login text.
  Negative ops `parse_key_file`, `open_key_slot`, `verify_key_register`,
  `verify_key_login` (one per bound field).
- `method.json` – `method_sig` of every kind (with the `pop` of an access key) and the proof text.
  Negative ops
  `material_hash`, `verify_method`, `verify_method_proof` (one per bound field; `method_other_slot` changes the slot
  alone, within the kind `key`).

## Deliberate choices (recorded in `docs/platform/spec-deviations.md` against 04-crypto.md section 4.17)
- Password input: a password or passphrase enters OPAQUE as the UTF-8 bytes of its Unicode NFC form, in all three
  implementations: the decomposed (NFD) spelling of the password gives the recorded record, `KE3`, session key and
  export key (vector `opaque.json#password.nfd`), while a password that is not NFC-equal fails (vector
  `opaque.json#login_password_not_nfc_equal`); an empty text or a lone surrogate is
  `header_invalid` in every client step (vectors `opaque.json#<step>_empty_password` and
  `opaque.json#<step>_lone_surrogate_password`).
- Fake answer: the `KE2` for an unknown identity is deterministic per identity under the setup only in its OPRF part
  (the first 32 bytes); `opaque-ke` 4 draws a fresh masking key, masking nonce and server key share for every answer,
  as for a real record.
  The vector `opaque.json#fake` fixes the whole message only through its seed.

## Formats
- Slots (04-crypto.md section 4.1): the slot check of the crypto layer accepts `password`, `passphrase:<b64u>` and
  `key:<uuidv7>` besides `passkey:` and `recovery`; the KEK form refuses `key:` (HPKE form, `accesskey.seal_slot`).
  The hub's own slot check of `PUT /v1/me/bundles/{slot}` is unchanged until AUTH-03.
- HPKE takes an optional AAD (only the access-key slot uses one; every other seal keeps the empty AAD).

## Error codes
None new.
The crypto layer refuses with the codes of 04-crypto.md section 8; the endpoints map them:
`header_invalid` of `normalize_handle` → `handle_invalid` (AUTH-05), of `parse_key_file` → `key_file_invalid`
(client, AUTH-04), of a wire message → `request_invalid`; a failed OPAQUE login (`decrypt_failed` at the client,
`signature_invalid` at the server) → `login_failed` (AUTH-05).

## Headers
`Content-Security-Policy`: `script-src 'self' 'wasm-unsafe-eval'` (ADR-019 as amended by ADR-563 section 11.2); every
other directive unchanged.
