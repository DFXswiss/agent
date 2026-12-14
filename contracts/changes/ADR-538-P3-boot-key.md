# ADR-538 step P3, part 1 – contract changes (boot key of the guest)

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-538 section 3 ("Cryptography in
the guest (P3)") and section 4 ("A guest without a boot key"), rule E-62.
This change is the guest-side foundation of
step P3: the guest draws a boot key and names its public key; nothing is sealed to it yet.
The central model relay,
its session grant and the `info` labels of the sealed items come with their own steps and change notes.

## Session start answer (`POST /v1/sessions` of the guest, 03-api.md section 7.1)

Producer: the guest's control process; consumer: the runner.

- `guest/sessions-create.response.json` gains the optional `boot_key` (`common.json#/$defs/b64u_32`): the public
  X25519 key of the guest's boot key (04-crypto.md section 4.15b) - the key pair the control process draws in its
  memory at each of its starts.
  Every answer of one control process names the same key; a restarted control process
  names another one.
  Absent: a guest before this change.
- Fixtures: `fixtures/guest/sessions-create.response/valid/boot-key.json`,
  `invalid/{boot-key-null,boot-key-padded,boot-key-short}.json`.
- Guest change file `src/agent_guest/contract_changes/ADR-538-P3-boot-key.json` (ADR-491): the guest version moves,
  and a gate for this guest is `guest_features.Change("ADR-538-P3-boot-key")`.
  No gate exists yet: the runner sends
  such a guest nothing new, it reads the key from the answer.

## Rules without a contract change

- The runner keeps the key of the newest start or resume of a session in `runner.session.boot_key` (runner migration
  `20261211140332_session_boot_key`; 02-data-model.md) and opens nothing with it.
  A `boot_key` that is no base64url
  text of 32 bytes is not the documented answer: the start fails with `sandbox_failed` and the details of every such
  answer, `{step: "create_session", guest_error: "guest_protocol", guest_status: null, cause}` (the `details` of
  `events/session.status`, unchanged in form and in its codes).
- The guest setting `AGENT_GUEST_CRYPTO_LIB` (default `/opt/agent-guest/crypto`): where the control process loads
  pyca `cryptography` from; the golden installs the wheels pinned in `images/versions.json` there for root alone
  (key-model.md KM-37).
  A control process that cannot load it from exactly that directory ends with
  `bootkey_unavailable <path>`.
- An item sealed to the boot key is the HPKE single-shot seal of 04-crypto.md section 1, `enc(32) || ct`; the guest's
  codes for a failed open are `hpke_short` and `decrypt_failed`.
  No endpoint takes such an item yet.

## Compatibility

Either order.
A runner before this change ignores `boot_key` in the answer (it reads `state` only).
A guest before
this change names no key: the runner keeps NULL and the session takes the former path (ADR-538 section 4).
The minimum
guest stand of the runner (05-runner.md section 3.9) is not raised by this change.
