# ADR-1252: The platform reads production with a Debug account of its own, proven by its own YubiKey

Status: Proposed (2026-12-15; owner decision of 2026-12-14, see Context).
Amends [ADR-110](110-dfx-debug-queries-by-the-platform.md) (who signs in) and fills the `dfx.debug` row of [ADR-538](538-a-runner-is-only-hardware.md) section 4 (P4).

- [KONZEPT](../KONZEPT.md): [E-31](../KONZEPT.md#e-31), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: `dfx.debug` stops using persons' wallet signatures.
  It reads production with one dedicated platform account whose only role is `Debug`, and every token of that account is proven by a real YubiKey of the platform (PIV slot 9a, Ed25519, PIN policy ONCE, touch policy NEVER) that is plugged into the host of the central executor and signs through a local ssh-agent socket.
  The DFX API does not support this today: it refuses a hardware key for a role outside `HardwareKeyRoles`, so a backend change (section 1, open decision D-1252-1) comes first.
  This pull request adds the design and the client (`agent_runner.dfxdebug.hardware_key`, `agent_runner.dfxdebug.key_check`); wiring it into `dfx.debug` is part of P4.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-14, verbatim: "wenn das so ist braucht unser agent dfx workspace einen eigenen echten yubikey, sonst geht es nicht".
The decision answers what happened when DFXswiss/backend `34beb5c2` went to production with the switch `hardwareKeyLogin` on (2026-12-14 22:21 UTC).

What the backend does at `34beb5c2`, from the code:

- `POST /v1/support/debug` is `RoleGuard(UserRole.DEBUG)`; Support, Compliance, Admin and SuperAdmin pass it as well (`role.guard.ts`, `additionalRoles[DEBUG]`).
  Debug is in `KycGatedRoles`, so the account also needs staff KYC clearance (`staff-kyc-clearance.ts`, a non-empty `verifiedName`), otherwise `403 STAFF_KYC_REQUIRED`.
- `AuthService.generateUserToken` (`auth.service.ts`) mints a token of a role in `HardwareKeyRoles` (SuperAdmin, Admin, Compliance, Support, RealUnit, Marketing) only with the proof of a hardware key; without it, while the switch is on, the wallet signature gives the pending account token (role `Account`, claim `hardwareKeyUser`, 10 minutes).
  A staff wallet therefore never gets the Debug role from its signature alone; it gets `Account`, and the debug endpoint answers 403.
- `Debug` is not in `HardwareKeyRoles` (tier 2 of `docs/login-factor-policy.md`, "not built yet"): a wallet whose role is exactly Debug still gets its role token from the signature alone.
- `HardwareKeyService.getTargetUser` refuses every hardware-key route (status aside) for a user whose role is not in `HardwareKeyRoles` with `403 HardwareKeyNotRequired`.
  A Debug account can therefore neither register nor use a YubiKey today.

What the platform does today: the runner executes `dfx.debug` with the task owner's stored wallet signature (ADR-110 section 2, `client.py`).
With a staff wallet that is now refused; with a Debug wallet it still works, but without any key: a stolen signature is the whole access.
ADR-538 moves `dfx.debug` to the central executor (P4), a host of its own that is neither the hub host nor a runner device (D-538-2); that host is not named yet.

## Decision

### 1. Identity: one platform account, role Debug only, separate from every person

- One production account (user data) of the DFX API with one wallet and one user whose role is `Debug`, nothing else.
  It belongs to no person: no person's mail, no personal KYC, no referral, no customer route.
  Debug is read only on the allow-listed debug endpoint (`DebugAllowedColumns`) and `POST /payIn/poll`; the platform's client sends no `poll` (ADR-110 section 4) and keeps it so.
- The wallet is a fresh EVM key generated offline by the owner for this purpose only; the platform stores only its sign-in signature (the first factor), as a platform secret record sealed to the central executor (ADR-538 section 5), never a person's record and never in a repository.
  The private key of the wallet stays offline with the owner and is needed only to renew the signature.
- Who creates it: the owner signs up the wallet at the API (`GET /v1/auth/signMessage`, `POST /v1/auth/signUp`), and an API admin with a proven session sets the role with `PUT /v1/user/:id` (`role: Debug`, guarded by `RoleGuard(SUPPORT)`).
- Staff KYC clearance (`STAFF_KYC_REQUIRED`): the clearance is a non-empty `verifiedName` that only an identity-verified path or a reviewed migration sets; for a service account the code foresees "a non-personal designation" (`staff-kyc-clearance.ts`).
  The account gets the designation `DFX agent platform - dfx.debug read-only service account` through a reviewed migration in DFXswiss/backend that names the account id, so no person's identity is attached and the clearance stays revocable by the same cron as every other.
- **Backend prerequisite (open decision D-1252-1).**
  The key must be mandatory for this account, and the backend must accept a key for it.
  Options:
  - (a) A per-account flag `hardwareKeyRequired` on user data, set only by a reviewed migration or an admin with a proven session; `RequiresHardwareKey` becomes true for a user whose account carries it, in every place that reads it today (`generateUserToken`, `JwtStrategy`, `getTargetUser`, `getStatus`).
    Effect: the platform account behaves like a tier 1 account; every other Debug wallet is unchanged.
  - (b) `Debug` joins `HardwareKeyRoles`.
    Effect: every Debug wallet of every person needs a YubiKey from the deploy on (tier 2 of `login-factor-policy.md` becomes tier 1 for Debug); simpler, but it changes the rule for persons and breaks every stored Debug signature until a key is added.
  - Recommendation: (a), behind no switch other than `hardwareKeyLogin`, because it implements exactly the owner's decision and changes nothing for persons.
    Either is a new backend rule, not a bug fix, so the owner orders it; until it is deployed the platform account must not be used (the `check` of section 4 refuses a Debug token without a key).

### 2. Key: where it sits and how it signs

- **Host:** the YubiKey sits in a USB port of the central executor's host (ADR-538, D-538-2), never in the hub host `dfxstuff` (D-538-2 rules the hub host out for every credential function, and E-83 keeps the hub application blind) and never in a runner device (E-62).
  Until the owner names that host (D-538-2), the key has no place and the platform has no production read access.
- **No passthrough:** the key is not passed through into a VM (`agent-core`, a login VM or a work VM): the central executor is the runner program as a host process (ADR-538 section 1), so the signing stays on the host.
  A narrow local socket stands in front of the key: an `ssh-agent` of a dedicated system user `dfx-hk` that loads only the YubiKey's slot 9a key through the PKCS#11 module `libykcs11` (`ssh-add -s`), at `/run/dfx-hk/agent.sock` with mode 0660 and group `dfx-hk`, of which only the central executor's service user is a member.
  The agent offers signing only (no `ssh-add -c` prompt, as nobody can confirm); nothing listens on a network port.
- **Slot and algorithm:** what the backend checks at registration (`piv-attestation.ts`): the key of slot 9a, Ed25519, generated on the YubiKey (attestation by f9 to a pinned Yubico root), firmware 5.7.0 or newer, PIN policy ONCE, touch policy NEVER, and the attested key equal to the signing key.
  Touch NEVER is what the backend demands and also the only policy an unattended reader can use; it means that whoever can use the socket can sign without a touch (section 5).
- **PIN:** PIN policy ONCE asks for the PIN once per power-up of the PIV application.
  The PIN, the PUK and the management key are set by the owner at the key's setup (section 4) and are random; the PIN is stored only as a platform secret record sealed to the central executor (ADR-538 section 5), never in a repository, an environment file or a log.
  When the central executor starts, and whenever the agent reports no key, it loads the key with `ssh-add -s` and hands the PIN through `SSH_ASKPASS` from memory (an askpass helper that reads one line from a pipe of the executor); the PUK and the management key are not on the host.
- **Unplugged or restarted:** without the key the agent holds no key: `prove` fails with "holds no active PIV key of the account: is the YubiKey plugged in?", `dfx.debug` answers `upstream_error` with that text (retryable), and nothing falls back to a signature-only sign-in.
  After a restart or a replug the executor loads the key again with the PIN; three wrong PINs block the PIV PIN, and only the owner with the PUK unblocks it (the executor tries once per start and reports the failure, it never retries a PIN).
- **Second key:** the owner registers a second YubiKey of the same setup, kept offline, so a lost or broken key does not stop the reads; adding a key is always free (backend "Stage 1"), and an admin revokes a lost one (`PUT /v1/hardwareKey/:id/revoke`).

### 3. Flow of `dfx.debug`

- `dfx.debug` becomes an operation of the central executor (P4).
  The hub routes it there; the session, the work VM and the runner devices see neither the signature nor a token, as today.
- **Session token per executor, not per request:** the executor signs in (`POST /v1/auth/signIn` with the platform signature) -> pending token -> `hardware_key.prove` (status, the account's active PIV key in the agent, challenge, the message check, `ssh-keygen -Y sign` through the socket, verify) -> role token with the claim `hardwareKey`, 12 hours.
  It keeps the role token in memory only (never in a record, an event or the database) and renews it by a new proof when less than 30 minutes are left or on a 401; a proven token is itself a session of a new proof (`getTargetUser`), so the renewal needs no new first factor while the key is plugged in.
  A restart of the executor starts with a new sign-in.
- **What is signed:** `hardware_key` signs only a message in the namespace of its purpose whose first line names that purpose, whose `api:` line is exactly the configured API URL and whose `account:` and `user:` lines are those of the session's own token; anything else is refused before the agent is asked.
- **Queries:** unchanged: the same DTO, the same formal checks and bounds (ADR-110 sections 4 and 6), the same allowlist on the server, no write.
  Who may use it changes: with the platform's own account, the release of a person's credential (ADR-110 section 3) no longer applies; the operation is open to the tasks of workgroups an admin of the organization releases for production reads (the same release as `loki.query`), and every use is audited.
- **Audit:** every query writes `dfx.read` as today, with the platform account's record as target instead of a person's; every proof writes a new audit action `dfx.key_login` (time, key id from the token, outcome, never a token, a challenge or a signature).
  On the API side every proof is a row of `hardware_key_login` (key, account, role, IP).

### 4. What the owner does by hand

1. Buy two YubiKey 5 series keys with firmware 5.7.0 or newer (`ykman info` shows the firmware), one for the host and one as the offline spare.
2. On an offline machine, for each key, set a random PIN, PUK and management key (`ykman piv access change-pin`, `change-puk`, `change-management-key --generate --protect`).
   Then generate the slot 9a key on the key with `ykman piv keys generate --algorithm ED25519 --pin-policy ONCE --touch-policy NEVER 9a 9a.pub.pem` and give it a certificate with `ykman piv certificates generate --subject "CN=DFX agent platform dfx.debug" 9a 9a.pub.pem`.
3. Generate the platform wallet offline, sign its sign-in message (`curl -s "https://api.dfx.swiss/v1/auth/signMessage?address=<address>"`), sign up, and ask an API admin to set the role `Debug` on that user (`PUT /v1/user/:id`); order the backend change of D-1252-1 and the migration with the KYC designation of section 1.
4. Plug the host key into the central executor's host (D-538-2), install `yubikey-manager`, `ykcs11` and OpenSSH, start the `dfx-hk` agent and load the key: `SSH_AUTH_SOCK=/run/dfx-hk/agent.sock ssh-add -s /usr/lib/x86_64-linux-gnu/libykcs11.so` (it asks for the PIN).
5. Register the key for the platform account, on that host, with the signature on standard input: `printf '%s\n' "$SIGNATURE" | python -m agent_runner.dfxdebug.key_check enroll --api-url https://api.dfx.swiss/v1 --address <address> --sock /run/dfx-hk/agent.sock`; repeat with the spare key plugged in instead.
6. Store the signature and the PIN as platform secret records of the central executor (the command of P4; until P4 is built, the platform keeps no production read access).
7. Check that it works: `printf '%s\n' "$SIGNATURE" | python -m agent_runner.dfxdebug.key_check check --api-url https://api.dfx.swiss/v1 --address <address> --sock /run/dfx-hk/agent.sock` must print `role=Debug hardwareKey=<id> expires=<time>` and `debug query ok: asset count=<n>`; unplug the key and run it again: it must fail with "is the YubiKey plugged in?".

### 5. Threats

| Threat | Today (stored wallet signature) | With the platform's key |
| --- | --- | --- |
| Stolen signature (backup, record, log) | Full Debug read access for as long as the signature is valid, from anywhere | Only the pending account token: the role needs the YubiKey on the host |
| Attacker with root on the central executor's host, key plugged in | Reads the opened signature and uses it from anywhere, also later | Signs proofs only while on the host and the key is plugged in; every proof is audited (section 3) |
| Attacker on the hub host `dfxstuff` | Nothing new (the hub never sees the signature) | Nothing: the key and the socket are not on the hub host |
| Attacker on a runner device or in a work VM | Today the runner opens persons' signatures (removed by P4) | Nothing: no key, no socket, no signature |
| Theft of the YubiKey | - | Needs the PIN as well (three tries, then blocked); an admin revokes the key |
| Misuse of the account beyond reads | Debug reaches only the debug endpoint and `poll` | Same; the platform client has no write |

Mitigations: the role Debug only (no staff role), the allowlist of the endpoint and its daily limit of persons read (`PII_READ_LIMIT`), the key only on the hardened central executor's host, the socket readable only by the executor's user, the audit on both sides, revocation of the key by an admin and of the KYC clearance by the cron, and the spare key offline.

## Consequences

- No production read by the platform until D-538-2 names the host, D-1252-1 is decided and deployed, P4 moves `dfx.debug` to the central executor, and the owner has done section 4.
- The persons' `dfx_debug` records (ADR-110 section 2) are no longer used by the platform once P4 runs with the platform account; `agent-platform credentials set-dfx-debug` stays until then.
- Built by this pull request: `agent_runner.dfxdebug.hardware_key` (the proof and the registration through an ssh-agent socket, with the message check) and `agent_runner.dfxdebug.key_check` (the owner's `enroll` and `check` of section 4), with tests against a double of the API and a real ssh-agent.

## Open decisions

- **D-1252-1** The backend change of section 1: (a) a per-account flag (recommended) or (b) Debug in `HardwareKeyRoles`.
- **D-538-2 (naming)** Which machine is the central executor's host: the key goes there.
