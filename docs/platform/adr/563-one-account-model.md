# ADR-563: One account model – three equal sign-in methods, one identity, one encrypted copy per method

Status: Accepted (2026-12-04, AUTH-01; the owner's rule E-55 and the owner's decisions of 2026-12-04).
Specified, not built: the work packages AUTH-02 … AUTH-08 (§16) build it; until each is merged the built state of the documents it names holds (register row of rule E-55 in `spec-deviations.md`).
Supersedes ADR-055 decisions 1–2, ADR-056 §4a and the confirmation exception of ADR-056 §4, ADR-071 §2 and §4 with their consequences, ADR-082 §7 and §9.10 and decision 6 of `decisions/KOR-22.md`; amends ADR-019 (the CSP, §11.2) and the library rule of `04-crypto.md` §1 (§11.1).
The superseded texts stay where they are, each marked with a pointer here.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): sections 10.4 and 10.5 are superseded where the signature of an active agent with full access does not count as the proof for a further agent, a main orchestrator or a sign-in method.
[ADR-5003](5003-the-steps-on-agents-sign-in-and-keys-are-open-to-the-full-access-agent.md) opened it, except adding a passkey, which is a known defect listed there (section 4, A4).

- [KONZEPT](../KONZEPT.md): [E-55](../KONZEPT.md#e-55), [E-12](../KONZEPT.md#e-12), [E-27](../KONZEPT.md#e-27), [E-03](../KONZEPT.md#e-03), [E-39](../KONZEPT.md#e-39), [E-49](../KONZEPT.md#e-49), [A3](../KONZEPT.md#a-3), [Idee 34](../KONZEPT.md#k-idee-34), [Idee 30](../KONZEPT.md#k-idee-30), [§1](../KONZEPT.md#k-1), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: One account model: email and password (OPAQUE), public key (access key) and passkey (PRF preferred, passphrase without PRF) are equal and independent; each protects the same identity through its own slot; adding a method needs the identity's signature; no human/agent account distinction; library exception for OPAQUE and `'wasm-unsafe-eval'` in the CSP;
  a portable profile for other products

## Context

- The owner's requirements "DFX Agent – Anforderungen an Authentifizierung und Verschlüsselung" (2026-12-04, German,
  quoted in [E-55](../KONZEPT.md#e-55)) ask for one account model with three equally available sign-in methods –
  email and password, public key, passkey (recommended) –, for registration and sign-in with a passkey that gives no
  PRF output, for the complete removal of the distinction between accounts of humans and accounts of agents, and for
  full parity of the web client and the API.
  Authentication and decryption stay separate; nothing on the server may
  open an identity without a secret of the account.
- Built state (`develop` at the time of this ADR):
  - **Identity.**
    Every account has one identity (X25519 `kem` + Ed25519 `sig`), drawn by the client at registration
    and stored only as encrypted copies ("slots") in the identity bundle: one per passkey and one `recovery` slot
    (`04-crypto.md` §4.1).
  - **Passkey.**
    A browser session needs a passkey: `browser_session.credential_id` is required and the session lookup
    joins the passkey.
    A passkey whose sign-in gives no PRF output is refused at registration, when added and in a
    recovery ([E-12](../KONZEPT.md#e-12), ADR-055, KOR-22).
  - **Agent alone.**
    An "account of an agent alone" ([E-27](../KONZEPT.md#e-27), ADR-071) registers with three
    Ed25519 signatures instead of WebAuthn, holds its identity sealed to its agent key and a handover secret, and is
    told apart from an account of a person by one runtime test: whether the account has an active passkey
    (`has_passkey`).
    That test decides the recovery to a new agent, the self-replacement of the main orchestrator
    and the refusal of the old confirmation form (ADR-071 §4, ADR-082 §7 and §9.10).
  - **No email, no password.**
    The platform stores no email address and has no password.
- The owner decided on 2026-12-04 (verbatim, binding):
  - Decision 5: "NO mandatory recovery code for accounts without a passkey.
    When the user sets a password, show a
    plain text notice that the account cannot be recovered if the password is lost.
    Nothing more (no extra step, no
    confirmation, no forced recovery code)."
  - Decision 7: "encrypted wallet seeds MAY be stored in […] (required for the system to work) […] The password
    method is offered for all wallets, including wallets holding funds; no restriction by balance." (§17; "[…]"
    shortens the name of a wallet service of another product)
  - The remaining decisions (quoted in full in [E-55](../KONZEPT.md#e-55), together with the requirements) accept the
    recommendations of the design report: OPAQUE (RFC 9807) with ristretto255,
    3DH and Argon2id and the OPRF seed outside the database as a hub environment secret; an own minimal PyO3/maturin
    binding of `opaque-ke` in this repository; email as a login handle verified once when it is added, unique only
    when verified, unverified reservations expiring after 24 h, fake OPAQUE records for unknown handles, email never
    opening anything and never a recovery path; the invitation stays required; passphrase and password strength of
    about 60 bits estimated entropy or a generated passphrase of at least five words, the same check in web and tool,
    online attempts limited like the recovery; the platform key (ADR-470) as a named exception; E-39 as a rule about
    the acting client; the key file with two seeds; the two rule changes of §11.

## Decision

### 1. One account, three equal sign-in methods

1. A **sign-in method** of an account is one of three kinds: `passkey` (WebAuthn; with PRF, or without PRF together
   with a passphrase, §6), `password` (an email handle and a password, OPAQUE, §3 and §4) and `key` (an access key, an
   X25519 + Ed25519 key pair held by the client, §5).
   An account has any number of methods of any kinds, at least one.
2. Each method on its own registers an account (with an invitation, unchanged, [§1](../KONZEPT.md#k-1)), signs in,
   unlocks the identity, adds and removes methods and finishes a recovery.
   No method is a precondition of another;
   the passphrase of a passkey without PRF is part of the passkey method.
3. The method that signed in never limits what the account can do: roles, rights, the management of the account and
   the API are the same for every method.
   The passkey is shown first and marked as recommended and most secure
   (`06-web.md` §3.7); the mark is information only.
4. A browser session can come from any method (`browser_session.method_id` replaces the required `credential_id`,
   AUTH-03); its key, certificate-free renewal, lifetime and sign-out follow ADR-102 unchanged.
   A client may also sign
   each request with its access key directly (key ID `key.<32 hex>`, §5), as the agent tool does today with its key.

### 2. One identity, one encrypted copy (slot) per method

1. The identity and its plaintext format do not change (`04-crypto.md` §4.1).
   Every method protects **this** identity;
   no method creates a second identity, and nothing existing is re-encrypted.
2. Slots (`04-crypto.md` §4.1): `passkey:<credential>` (PRF, unchanged), `passphrase:<credential>` (passkey without
   PRF), `password` (at most one per account), `key:<key_id>` (one per access key) and the optional `recovery` slot.
   Each slot binds user and slot name: AES-GCM with `AAD = P‖"bundle\0"‖user_id‖"\0"‖slot` for the KEK-based slots,
   HPKE with that AAD and `info = P‖"bundle-key\0"‖…` for the access-key slot.
3. A slot ciphertext can only be made from the plaintext identity.
   Writing one therefore requires a client that has
   unlocked the identity by a valid method – a cryptographic precondition, not a policy (§7).

### 3. Password method: OPAQUE (RFC 9807)

1. **Protocol.**
   OPAQUE-3DH of RFC 9807 with ristretto255 (OPRF and key exchange), SHA-512, HKDF-SHA-512,
   HMAC-SHA-512 and Argon2id as the key stretching function; the exact profile, the identities, the context and the
   wire sizes are `04-crypto.md` §4.17.
   The password never leaves the client, and nothing the hub stores (the
   registration record) or sees (the login messages) lets it test a password without the OPRF key.
2. **OPRF key outside the database.**
   The hub's OPAQUE server setup (OPRF seed, server key-exchange key, fake key pair)
   is the hub environment secret `AGENT_HUB_OPAQUE_SETUP`, like `AGENT_HUB_SIGNING_KEY`: never in the database, an
   export or a backup.
   A copy of the database or of a backup alone allows no offline guess.
3. **Export key → slot.**
   The OPAQUE export key (64 bytes, known only to the client after a successful registration or
   login) yields `KEK_pw = HKDF(export_key, P‖"password-kek\0"‖user_id)`, the key of slot `password`.
4. **Login.**
   `POST /v1/password/login/begin` and `/finish` (`03-api.md` §4.1a): one OPAQUE login, which also binds the
   new browser session key (`04-crypto.md` §5.14.2).
   The answer carries the `password` slot; the client opens it with
   `KEK_pw`.
   Authentication alone opens nothing: the hub never holds the export key.
5. **Unknown handles** get a fake answer (RFC 9807 §10.9) that has the same form and timing class as a real one, so a
   login does not tell whether an account exists.
6. **Online attempts** are limited like the recovery: 5 per hour per source (an IPv4 address or an IPv6 /64 network, `03-api.md` §1) and 20
   per day per handle (every
   `begin` counts, a successful `finish` returns its count), on top of the anonymous limit (`03-api.md` §1).
   Every
   OPAQUE login counts against these limits, whatever endpoint carries it: `password/login/begin`, a proof ceremony
   with a password (`me/proof/begin` with `ke1`, §7.2) and the passphrase unlock (per credential, §6.2).
   A signed-in
   session therefore cannot test passwords faster than an anonymous caller.
   A **registration** never evaluates the
   OPRF key of an existing record: the server's credential identifier is a record identifier the hub draws fresh at
   every registration `begin` (`04-crypto.md` §3, §4.17), so `register/begin` (any of the three registration paths) is
   no guessing oracle and needs no attempt limit of its own.
7. **Argon2id with an individual salt.**
   In OPAQUE the KSF salt is fixed (RFC 9807); the per-account individuality
   comes from the OPRF output, which is keyed by the hub's secret and the record's identifier, fresh for every
   registration.
   This meets the purpose of
   "Argon2id mit individuellem Salt" (no precomputation across accounts, one Argon2id run per guess and account) and is
   recorded here as the way the requirement is met.
8. **Changing the handle or the KSF parameters** registers the password anew: a new record, a new export key, a new
   `KEK_pw` and a new `password` slot.
   For a new handle the hub keeps the current record and slot and holds the new
   record, slot and `method_sig` as pending until the new handle is verified, then swaps both in one transaction; an
   unverified new handle expires after 24 h and leaves the current method untouched.
   A KSF upgrade (same handle) swaps
   record and slot in the request that brings them (`04-crypto.md` §5.14.3, §5.14.5).

### 4. Email: the login handle of the password method

1. The email address is the **handle** of a password method, nothing else.
   It is normalised and checked exactly as
   `04-crypto.md` §4.17 defines (the one definition).
   Passkey and key methods have no email.
2. **Verified once, when it is added.**
   Adding a handle (at registration or later) sends one verification mail with a
   16-byte code (as a typed code and as a link with the method ID and the code in the fragment); entering it verifies
   the handle.
   The
   verification is not a login factor: no login ever sends a mail, a link or a code ("kein Magic Link und kein
   E-Mail-Einmalcode").
3. **Uniqueness only for verified handles.**
   Only a verified handle finds a password record at login, and a handle is
   verified for at most one method.
   An unverified handle is a reservation of its method only; it expires after 24 h:
   a password method whose handle was never verified is then removed with its record and slot (the account of an
   unfinished registration is removed by the existing 24 h job), and a pending new handle of a verified method simply
   lapses (§3.8).
   A password method counts as a sign-in method (`last_method`, §7.3) only while its handle is
   verified.
   A verification of a handle that another method holds verified fails with `handle_taken` – shown only to
   the person who just proved control of that mailbox, so registration is no oracle for others.
4. **Email never opens anything and is never a recovery path.**
   There is no reset endpoint and no flow in which a mail
   gives access to an account or its data.
   A taken-over mailbox gives the attacker nothing but the ability to verify a
   handle of an account it already controls.
5. The hub sends the verification mail itself (outbound mail of the hub, configuration named by AUTH-05).
   It sees the
   handle in clear (`04-crypto.md` §7).

### 5. Public-key method: the access key

1. The existing Ed25519 signature login is generalised to an **access key** that every account may hold: a key pair
   of the existing form, X25519 `kem` + Ed25519 `sig`, with a fingerprint over both (`04-crypto.md` §4.16).
   The
   Ed25519 half proves possession; the X25519 half opens the slot `key:<key_id>` (HPKE-sealed to it) – Ed25519 alone
   cannot open anything, so both halves are required.
2. **Key file.**
   Both 32-byte seeds in one canonical JSON file (`04-crypto.md` §4.16).
   No `r` and no hub-side secret is
   needed: the key file alone signs in and unlocks.
3. **Sign-in.**
   `POST /v1/keys/login/begin` returns a challenge; the client signs the key-login text with the access
   key; `/finish` creates the same browser session as a passkey login and returns the slot `key:<key_id>`.
   A command
   line client may instead sign every request with `key.<32 hex>` (`agent-request-v1`).
4. **In the browser** (requirement "nicht ausschliesslich über CLI"): the key pair is generated with WebCrypto and
   offered as a file download; sign-in imports the file through a file input; "Stay signed in" keeps the identity as
   for every method (ADR-102).
5. **Registration** `POST /v1/keys/register` replaces `POST /v1/agent-accounts` (deprecated for one release, then
   `410`): the key-register text is signed by `sk_inv` of the invitation, the new identity and the access key
   (`04-crypto.md` §4.16) – the three proofs of ADR-071 §1, now for any account.
   *Deviation from "use what already
   exists" (REVIEW.md):* `POST /v1/agent-accounts` has a different job – it registers an account **and** an active
   delegated agent row (agent key, identity sealed with the handover secret `r`, label, claim hash) and names an
   "agent account" in the API contract, which [E-55](../KONZEPT.md#e-55) removes from the contracts.
   The new endpoint
   registers an account with a sign-in method and creates no agent; its proof structure is reused unchanged.

### 6. Passkey with and without PRF

1. **With PRF** nothing changes: the sign-in unlocks without a further input (`KEK_i`).
2. **Without PRF** registration and sign-in work as well.
   Whether a PRF output exists is decided at the sign-in
   gesture (gesture 2 of the registration, every login; KOR-22 decision 1 stays).
   Without one:
   - **Registration:** the browser shows a plain, non-blocking notice that this passkey gives no PRF and that this
     combination does not reach the highest security level, and asks for a passphrase (strength §8; the recovery notice
     of §9).
     The passphrase is registered with OPAQUE under the passkey's credential (`passphrase:<credential>`, the
     client identity and `KEK_pp` of `04-crypto.md` §3).
     The registration is **not** withdrawn.
   - **Sign-in:** an already authorised decryption state – the device key of "Stay signed in" / "Remember this
     browser" (ADR-102, `AAD = P‖"device-bundle\0"‖user_id`) – unlocks without a question; otherwise the passphrase is
     asked for (`POST /v1/passphrase/unlock/begin|finish`, signed by the new session; limits of §3.6 per credential).
     The optional recovery code stays offered.
   - **Existing account:** a passphrase for a passkey is set only by a client with the unlocked identity (§7).
     A
     passkey of an existing account that gives no PRF on this device and has no passphrase yet unlocks as before (device
     key, recovery code, another method) and is offered the passphrase after that unlock.
3. The notice never blocks: it is one text block next to the passphrase field, with no confirmation and no extra
   screen.
   It replaces the "PRF required" message of ADR-055 decision 1 and KOR-22 decision 6.

### 7. Adding, replacing and removing a method

1. **Signature by the identity.**
   Every new method and every new or replaced slot carries `method_sig`, an Ed25519
   signature of the identity over the method-add text (`04-crypto.md` §4.18: kind, method ID, the hash of the method's
   public material, the slot name and the hash of the slot ciphertext, user).
   The hub verifies it against the
   registered identity; only a client holding the unlocked identity can make it, so no server path can grant
   decryption.
   This also closes today's gap that `PUT /v1/me/bundles/passkey:<credential>` accepts any session
   (a hub could overwrite a slot – denial of service – but never gain decryption).
   The hub requires it on the paths of
   the new methods from AUTH-03 and on the legacy passkey and recovery writes from AUTH-07 (`04-crypto.md` §4.18).
2. **Fresh proof.**
   Adding, replacing or removing a method, replacing the recovery code and confirming a new main
   orchestrator need a fresh proof of a method of the account: a session whose login finished at most 300 s ago, or a
   proof ceremony `POST /v1/me/proof/begin` (the `recovery_rotate` ceremony of KOR-01, generalised to every method:
   passkey assertion, OPAQUE login, access-key signature; `04-crypto.md` §5.14.5).
   A request signed by an access key
   is a proof by itself.
   The ceremony replaces `POST /v1/me/recovery/begin`, which stays as its alias for one release.
3. **Removal** of a method deletes its slot and its record (since rule [E-66](../KONZEPT.md#e-66) their rows stay in
   `hub.row_history` without the sealed `ct`); the last sign-in method cannot be removed (`last_method`,
   generalising `last_passkey`; a password method counts only while its handle is verified, §4.3).
   The optional
   recovery code is not a sign-in method.
4. **No reset.**
   No endpoint resets a password, a passphrase or an email to open an account; "forgot password" means
   another method or the recovery code, otherwise the identity is lost (§9).

### 8. Strength of passwords and passphrases

1. A password or passphrase is accepted only when zxcvbn's estimated number of guesses (`guesses`) is at least 2^60
   (which implies score 4), or when it is a passphrase the client generated with at least five
   words drawn uniformly from a list of 7776 words (the EFF large list; 5 words ≈ 64.6 bits).
   Short PINs never pass.
2. The same check runs in the web client and in the agent tool: the estimator is zxcvbn 4.4.2 with its own frequency
   lists – in the web client the original JavaScript library (`zxcvbn` 4.4.2 on npm), in the agent tool its Python
   port (`zxcvbn` 4.4.28 on PyPI, a port of 4.4.2 with the same lists) –, both pinned, without user inputs, on the
   NFC form of the secret.
   Shared vectors (`contracts/vectors/strength.json`, AUTH-05) pin accept and refuse for both,
   with cases within one order of magnitude on either side of the threshold; a vector on which the two disagree fails
   AUTH-05, which then uses one implementation for both instead.
   The hub never sees the secret and cannot check it; the
   online limits of §3.6 and the Argon2id cost per guess carry the server side.
3. The offer to generate a passphrase is shown next to every password and passphrase field.

### 9. Recovery

1. **No mandatory recovery code** for any account (owner's decision 5; [E-13](../KONZEPT.md#e-13) unchanged).
   When a
   user sets a password, or a passphrase for a passkey without PRF, the client shows one plain text notice that the
   account cannot be recovered if the password (passphrase) is lost.
   Nothing more: no extra step, no confirmation, no
   extra screen, no forced code.
   The same notice stands next to the download of a new access key.
2. The recovery code stays available as an optional means of every account, created in the settings or by the tool
   (`recovery new`) and replaced after every recovery (unchanged, `04-crypto.md` §5.5).
3. A recovery (code entered, identity opened, proof signed) ends by adding **one new method of any kind** – a passkey,
   a password or an access key – in the web client and in the tool alike: `recovery/finish` either starts a new
   passkey (as today) or opens a session of the account that adds the new method through the ordinary method
   endpoints, the recovery counting as the fresh proof (`04-crypto.md` §5.14.6).
   The agent variant of
   `recovery/finish` (ADR-071 §3) becomes this generic form; a delegated agent is paired afterwards like any pairing.
4. Loss of every method and of the recovery code loses the identity (unchanged, `04-crypto.md` §5.5 step 4).

### 10. No human/agent account distinction; what stays

1. There is no account type and no runtime classification of an account as a human's or an agent's anywhere: not in
   the data model, the API, the contracts, the web client, the agent tool, the tests or the documents.
   The test
   `has_passkey` and every branch on it are removed (AUTH-07).
   No registration, sign-in, right or recovery depends on
   such a classification.
2. The "account of an agent alone" ([E-27](../KONZEPT.md#e-27), ADR-071) is an ordinary account whose method is an
   access key.
   Its registering agent tool holds the access key; it is the account's holder, not a delegated agent.
3. **Delegated agents stay** ([Idee 34](../KONZEPT.md#k-idee-34), ADR-056, ADR-082): a delegated agent key
   (`agent.<32 hex>`, `hub.agent`) is a technical difference between clients, allowed by the requirement because it is
   bound to the delegation, not to a kind of account.
   Exactly one main orchestrator per account stays
   (amended by [ADR-432](432-any-number-of-orchestrators.md): any number of orchestrators per account; §10.4 applies to
   each new one).
4. **Confirming a new main orchestrator** needs the fresh proof of §7.2 by a sign-in method of the account – a passkey
   gesture, a password login or an access-key signature –, never the delegated agent key alone.
   This replaces "only
   with the person's passkey approval" (ADR-056 §4a, idea 34 read through [E-55](../KONZEPT.md#e-55)) and the
   self-replacement of an account without a passkey (ADR-071 §4): an access-key holder confirms with its key, every
   other account with its own method, by the same rule.
5. **The written exceptions of [E-49](../KONZEPT.md#e-49)** become: (a) a WebAuthn ceremony needs an authenticator –
   a property of the passkey method, not of an account; the tool opens the browser for it (`n/a` row of the parity
   matrix, §14); (b) a new main orchestrator needs a sign-in method's fresh proof (§10.4); (c) a check for humans
   ([E-39](../KONZEPT.md#e-39)) is solved through the remote control by the account holder in a client the holder
   operates; a delegated agent key never takes over the screen.
   All three are rules about the acting client or the
   method, none about an account type.
6. Not part of the split and unchanged: `hub.principal.kind` (`user`, `device`), the principal kind `agent` of a
   delegated key, `event.author_kind`, `task.completed_by` (who acted), the hosted orchestrator's limits (ADR-320),
   the quoting of working modes (ADR-098).

### 11. Rule changes

1. **Library allow-list (`04-crypto.md` §1).**
   Exception: OPAQUE only through `opaque-ke` 4.x – in Python through an
   own minimal PyO3/maturin binding kept in this repository (no third-party Python OPAQUE wrapper), in the browser
   through `@serenity-kit/opaque` (a WASM build of `opaque-ke`); both pinned by version and hash.
   Argon2id outside
   OPAQUE – the KSF cross-check of the vectors – uses pyca `cryptography` (`Argon2id`, OpenSSL ≥ 3.2).
   The zxcvbn
   estimators of §8 are no cryptographic libraries.
   Nothing else is added.
2. **CSP (ADR-019, `03-api.md` §1).**
   `script-src 'self' 'wasm-unsafe-eval'`: only same-origin scripts run, as
   before, and `'wasm-unsafe-eval'` lets those scripts compile WebAssembly; inline script and `eval` stay forbidden.
   `@serenity-kit/opaque` carries its WebAssembly inside its JavaScript (base64) and compiles it itself, so the module
   arrives in a lazily loaded, content-hashed JS chunk of the build that the existing SRI covers (`06-web.md` §10.2);
   there is no separate `.wasm` request.
   The header and its test change in AUTH-02 (`http/headers.py`,
   `tests/platform/hub/core/test_static_headers.py`), not in this documentation change.

### 12. Platform key: a named exception

The platform key (ADR-470, [E-50](../KONZEPT.md#e-50)) gives every certified platform device every user's credential
key `CK`.
Requirement 5 ("full root access must not decrypt inactive accounts") therefore does not hold for the
credential records of an account when "server" includes the operator's platform devices: whoever controls a certified
platform device reads every user's credentials, active or not.
This is the **named exception AUTH-X1**, accepted by the
owner on 2026-12-04 and not redesigned now.
It does not extend to the identity: no platform device, hub or key of the
operator ever holds an identity or a slot key.

Target of [ADR-538](538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)): from step P6 the exception
narrows to the central executors of the platform - only they hold a platform key and, among platform devices, a
user's `CK`; runner devices of the platform hold none.
Devices of an organization keep the `CK` they receive with the
consent of ADR-060 until open decision D-538-1 (ADR-538 §6, §9).
This section describes the state built today.

### 13. Threat model and its limits

- Attacker: Copy of the database or of a backup
  - Protection: OPAQUE records need the OPRF key, which is outside the database; slots need a KEK the hub never had
  - Residual risk: Metadata (`04-crypto.md` §7), email handles in clear
- Attacker: Full root on the hub device (database **and** `AGENT_HUB_OPAQUE_SETUP`)
  - Protection: One Argon2id run (64 MiB, t = 3, p = 4) per guess and account; the strength minimum of §8
  - Residual risk: **No software-only scheme stops offline guessing here.**
    Strong passwords and passphrases hold; weak ones fall (the requirement asks to consider this separately; §8 is the control).
    Passkey (PRF) and access-key slots are not guessable.
    Once the central executor runs on the hub host (D-538-2 as changed on 2026-12-16), full root on the hub device also reaches the central executor's keys and every credential and organization key they open ([ADR-538](538-a-runner-is-only-hardware.md) §8 "Compromised hub host").
- Attacker: Active hub during the attack
  - Protection: SRI and the reproducible build (ADR-019)
  - Residual risk: It serves the JavaScript (ADR-019): every client that loads the page while the hub is controlled is compromised – inside "active clients may be compromised" of the requirement
- Attacker: Inactive accounts under full root
  - Protection: Nothing on the hub opens a slot without a secret of the account
  - Residual risk: The platform-key exception (§12) for credential records; offline guessing of weak passwords (row above)
- Attacker: Email takeover
  - Protection: The handle opens nothing and is no recovery path (§4.4)
  - Residual risk: –
- Attacker: Server-side "reset" or method add
  - Protection: `method_sig` of the identity, no reset endpoint (§7)
  - Residual risk: Denial: a hub can delete records or slots
- Attacker: Online guessing
  - Protection: Limits of §3.6 per source and handle; fake records; registration is no oracle (fresh record identifier)
  - Residual risk: Slow guessing of weak secrets within the limits.
    Anyone who knows an email address can use up the 20 attempts per day of that handle and so block its password sign-in for the day (the recovery limit has no such effect, its identifier is secret); the account's other methods and a "Stay signed in" browser still work
- Attacker: Secrets already stolen (a password, a key file, a recovery code)
  - Protection: Removal of that method; a new recovery code
  - Residual risk: What was read before; with the identity itself, everything until the account rotates (no rekey, ADR-082 §5)

### 14. Frontend/API parity

1. The web client and the API (agent tool) offer every method for registration, sign-in, method management and
   recovery, with the same rules, limits and checks.
2. A parity matrix test (AUTH-08) runs {passkey with PRF, passkey without PRF, password, access key} × {register,
   sign in, add, remove, recover} once through the web client (Playwright, `web/e2e`) and once through the agent tool
   against the real hub (`tests/platform/tool/realhub`), with shared request fixtures (`contracts/fixtures`).
3. The passkey cells of the tool are `n/a` with their reason (a WebAuthn ceremony needs an authenticator; the tool
   opens the browser), recorded as today in `agent_hub/agents/scope.py` EXCEPTIONS; every other cell runs.
4. The existing route parity test (`tests/platform/test_agent_parity.py`) keeps failing for a web route without a tool
   command.

### 15. Migration of existing accounts

1. Identities and slots stay byte-identical; nothing is re-encrypted.
2. The data model change of AUTH-03 (`hub.auth_method`, `browser_session.method_id`, the widened slot check) fills one
   method row per passkey and links existing sessions.
3. An account of an agent alone converts on its tool's next command: the tool turns its agent key into an access key
   (method `key`, slot `key:<key_id>` sealed to the same X25519 key, `method_sig` by the identity it holds), then
   deletes the old `bundle_ct` with `r` (a secret, never kept in `hub.row_history`, E-66) – the conversion pattern of ADR-082 §5.
   The old confirmation form `bundle_ct`
   is then refused for every account (`409 client_outdated`), whatever its methods.
4. Accounts whose passkey gives no PRF are offered a passphrase after their next unlock (§6.2).
5. Clients that send an old form get `client_outdated`, as today.

### 16. Work packages

- Package: AUTH-01
  - Scope: This specification and rules (documents only)
  - Contract note: `contracts/changes/AUTH-01.md`
- Package: AUTH-02
  - Scope: Crypto core: OPAQUE binding, KSF, slot, access-key and method-add formats in `agent_hub/crypto`, the runner copy and `web/src/core/crypto`; vectors `opaque.json`, `access-key.json`, `method.json`; the CSP header
  - Contract note: `AUTH-02`
- Package: AUTH-03
  - Scope: Data model: `hub.auth_method`, `browser_session.method_id`, generalised session lookup, `last_method`, `method_sig` on slot writes, the proof ceremony
  - Contract note: `AUTH-03`
- Package: AUTH-04
  - Scope: Access key: endpoints, key file in login, invitation and settings, tool commands; `/v1/agent-accounts` deprecated
  - Contract note: `AUTH-04`
- Package: AUTH-05
  - Scope: Password: OPAQUE endpoints, email handle and its verification, strength check and vectors, web and tool
  - Contract note: `AUTH-05`
- Package: AUTH-06
  - Scope: Passkey without PRF: passphrase slot and unlock, the non-blocking notice; replaces the PRF-required screens
  - Contract note: `AUTH-06`
- Package: AUTH-07
  - Scope: Removal of the human/agent split in code, tests, guide and documents; conversion of accounts of an agent alone
  - Contract note: `AUTH-07`
- Package: AUTH-08
  - Scope: Parity matrix and end-to-end tests of every method
  - Contract note: `AUTH-08`

### 17. Portable profile for other products

Other products (a wallet app, a wallet service) can adopt this model without this repository's code.
What is the
same and what differs:

1. **Same:** the slot model (one protected secret, one encrypted copy per method, each bound to account and slot);
   the method-add signature rule (or, where the product has no identity signature key, an equivalent proof made only
   with the unlocked secret); the OPAQUE profile and its parameters (`04-crypto.md` §4.17; `@serenity-kit/opaque` also
   runs in Node, so a Node service needs no Python binding); the strength rule of §8 with the shared vectors; the email
   policy of §4; the fake records; the online limits; the notice of §9; the PRF capability check and its non-blocking
   notice; the vector format and the parity matrix.
2. **Different – the protected secret.**
   A wallet product protects its wallet seed (BIP-39 entropy) instead of an
   X25519/Ed25519 identity: an existing wallet's seed (today derived from PRF on the client) becomes the protected
   secret and is encrypted once per added method; a new wallet draws a random seed and encrypts it under every method
   it adds, a PRF method included.
3. **Different – the domain prefix.**
   Every label is used under the product's own prefix: `P_product = "<product>/v1/"`,
   a protocol constant of that product (not a host name of a deployment), in every HKDF info, AAD, signature text, the
   OPAQUE client identity, the OPAQUE record identifier and the OPAQUE server identity (the OPAQUE context stays
   empty, `04-crypto.md` §4.17).
   A signature, ciphertext or OPAQUE record made for one product is never
   accepted by another.
   This platform's prefix stays `agent.dfx.swiss/v1/`.
4. **Storage of encrypted secrets.**
   A service that stores the slots stores ciphertexts only, never a seed, a private
   key or a KEK in plaintext (owner's decision 7: encrypted wallet seeds may be stored; such a service's own rule that
   "seeds or private keys never move into the service" is amended to "never in plaintext").
5. **Stakes.**
   The password method is offered for every wallet, whatever it holds (owner's decision 7).
   Because an
   offline guess after a full compromise of such a service is a theft, the strength minimum of §8 is a floor, never
   lowered.
6. **Public-key sign-in** may follow the product's existing address-signature login; opening the seed still needs an
   X25519 key as in §5, because a signature key alone cannot open a slot.

## Superseded statements

Each stays in its document with a pointer to this ADR (point 2 of [Teil D](../KONZEPT.md#teil-d--pflege): a former
rule is never deleted):

- Statement: Registration only with a PRF passkey; a passkey without PRF is refused at registration, when added and in a recovery
  - Where: [E-12](../KONZEPT.md#e-12), ADR-055 decisions 1–2, `decisions/KOR-22.md` decision 6, `04-crypto.md` §5.1 step 6, §5.4 step 4, §5.5 step 3, §5.6, `06-web.md` §3.2, §3.3, §3.5, §3.6, `key-model.md` KM-02
  - Replaced by: §6
- Statement: The user creates only a passkey
  - Where: [E-03](../KONZEPT.md#e-03)
  - Replaced by: §1: only a sign-in method of the user's choice
- Statement: An agent alone has an account without a passkey; idea 34 stays for accounts of persons
  - Where: [E-27](../KONZEPT.md#e-27), [A3](../KONZEPT.md#a-3), ADR-071 §4, `11-agent-access.md` §1, §5.5, §6
  - Replaced by: §10.2, §10.4
- Statement: Mandatory real recovery code for an account of an agent alone
  - Where: ADR-071 §2
  - Replaced by: §9.1
- Statement: A new main orchestrator only with the person's passkey approval
  - Where: ADR-056 §4, §4a, [Idee 34](../KONZEPT.md#k-idee-34) as read until now, `key-model.md` KM-29
  - Replaced by: §10.4
- Statement: The registering agent of an account alone holds the identity as an agent; the old form is refused only for accounts with a passkey
  - Where: ADR-082 §7, §9.10
  - Replaced by: §10.2, §15.3
- Statement: The written exceptions of E-49
  - Where: [E-49](../KONZEPT.md#e-49)
  - Replaced by: §10.5
- Statement: Clicking in the remote control only by "the human"
  - Where: [E-39](../KONZEPT.md#e-39)
  - Replaced by: §10.5 (c)
- Statement: `script-src 'self'` without exceptions; WebCrypto and pyca only
  - Where: ADR-019, `03-api.md` §1, `04-crypto.md` §1
  - Replaced by: §11
- Statement: Users set up a passkey (PRF required); an agent alone with `register --own-account`, a recovery code at registration, the person's approval for accounts of persons
  - Where: `spec/01-requirements.md` R-1.6, R-1.14
  - Replaced by: §1, §6, §9, §10
- Statement: The user creates the passkey and nothing else
  - Where: ADR-056 §6
  - Replaced by: §1
- Statement: "Human user" and "the registering agent of an account without a person" as principals
  - Where: `key-model.md` §1, §2
  - Replaced by: §10
- Statement: Rows that tell an account of an agent alone from an account of a person; the kind `person`
  - Where: `agent-parity.md` (Actions, Without a person)
  - Replaced by: §10, §14
- Statement: E2E-30, E2E-54, E2E-63
  - Where: `spec/07-testing.md` §2.1
  - Replaced by: §6, §10, §14
- Statement: Invitation and first login: passkey with PRF, PRF required
  - Where: `spec/00-overview.md` §8, `PLATFORM-DESIGN.md` §4
  - Replaced by: §1, §6
- Statement: Register rows citing E-12, `last_passkey`, the person's passkey gesture (A3, E-27), `prf_missing`
  - Where: `spec/15-prerequisites.md` §5
  - Replaced by: §6, §7.3, §10.4
- Statement: Slots `passkey:` and `recovery` only; `browser_session.credential_id` required
  - Where: `spec/02-data-model.md` §2
  - Replaced by: §1.4, §2.2
- Statement: "A new passkey must deliver PRF"; the unlock order without PRF
  - Where: ADR-006
  - Replaced by: §6
- Statement: The pairing confirmed by the passkey gesture
  - Where: ADR-067
  - Replaced by: §10.4

Each of these places carries a pointer here.
The texts that describe the built behaviour to its users or encode it –
the agent guide `src/agent_platform/guide.md` (served as `/agents.md`) and the tests that encode the split – change
with the code that changes the behaviour (AUTH-06, AUTH-07), so the guide never describes a tool that does not exist
yet.
The legacy documents of the old hub (`*-PROTOCOL.md`) stay unchanged ([README](../README.md)).

## Consequences

- One rule for every account: three methods, one identity, no account types.
  The parity of web and API is tested, not
  asserted.
- New third-party cryptography (`opaque-ke` through two builds) and a CSP relaxation for WebAssembly; both pinned and
  limited to OPAQUE (§11).
- A forgotten password without another method or a recovery code loses the identity; the user is told once, in plain
  text, when setting it (§9.1).
- A full compromise of the hub device allows offline guessing of weak secrets; the strength minimum is the control
  (§13).
- The hub learns email handles (§4.5) and which methods an account has (`04-crypto.md` §7).
- Contracts: announced in `contracts/changes/AUTH-01.md`; each package adds its own note.
- Related open work of another session: a pull request that treats a passkey without PRF as a failure (its "try again
  with another passkey" screens) is superseded by §6; its capability detection and its notice texts remain reusable
  by AUTH-06, and an audit of the PRF outcome becomes `auth.register` with `decryption: prf|passphrase`.

## Alternatives considered

- **Argon2id-derived signing key instead of OPAQUE** (no WebAssembly, no CSP change): a copy of the database alone
  would allow offline guessing, and the salt must be served before login.
  Rejected by the owner's decision 1.
- **A third-party Python OPAQUE wrapper:** young and not audited.
  Rejected by decision 2 in favour of an own minimal
  binding.
- **A mandatory recovery code for accounts without a passkey:** rejected by decision 5.
- **Email as a recovery path or a magic-link login:** against the requirement (email opens nothing).
- **One seed split by HKDF for the key file:** simpler to keep, but a new form; rejected for the existing two-seed form
  (decision on the key format).
- **Redesigning the platform key now:** deferred; documented as AUTH-X1 (§12).

## Deviation from DESIGN.md

None.
