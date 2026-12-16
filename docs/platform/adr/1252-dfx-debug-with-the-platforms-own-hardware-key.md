# ADR-1252: The platform reads production with a read-only account of its own, proven by its own YubiKey

Status: Proposed (2026-12-15; owner decision of 2026-12-14, see Context).
Amends [ADR-110](110-dfx-debug-queries-by-the-platform.md) sections 2 (who signs in) and 3 (who may use `dfx.debug`), and fills the `dfx.debug` row of [ADR-538](538-a-runner-is-only-hardware.md) section 4 (P4).
Amended 2026-12-16 (decision of the owner that changes D-538-2 of ADR-538): the central executor's host is the hub host (Context, sections 2, 4 and 5, Consequences, open decisions).
The key serves the central executor; where it is plugged in and how the executor in the hub host's VM reaches it is open (section 2, "Host", and open decisions).

- [KONZEPT](../KONZEPT.md): [E-31](../KONZEPT.md#e-31), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [A25](../KONZEPT.md#a-25)
- Deviates from DESIGN.md: no
- Summary: `dfx.debug` stops using persons' wallet signatures.
  It reads production with one dedicated platform account whose only role reaches the debug endpoint and nothing that writes, and every token of that account is proven by a real YubiKey of the platform (PIV slot 9a, Ed25519, PIN policy ONCE, touch policy NEVER) that serves the central executor and signs through an ssh-agent of the executor's own user.
  Where the key is plugged in and how the executor in the hub host's VM reaches it is open (section 2, "Host").
  The DFX API supports neither part today: the role Debug also reaches write routes, and the API refuses a hardware key for a role outside `HardwareKeyRoles`; a backend change (section 1, decision D-1252-1) comes first.
  This pull request adds the design and the client (`agent_runner.dfxdebug.hardware_key`, `agent_runner.dfxdebug.key_check`); wiring it into `dfx.debug` is part of P4.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-14, verbatim: "wenn das so ist braucht unser agent dfx workspace einen eigenen echten yubikey, sonst geht es nicht".
The decision answers what happened when the DFX API's backend at `34beb5c2` went to production with the switch `hardwareKeyLogin` on (2026-12-14 22:21 UTC).

What the backend does at `34beb5c2`, from the code:

- `POST /v1/support/debug` is `RoleGuard(UserRole.DEBUG)`; Support, Compliance, Admin and SuperAdmin pass it as well (`role.guard.ts`, `additionalRoles[DEBUG]`).
  Debug is in `KycGatedRoles`, so the account also needs staff KYC clearance (`staff-kyc-clearance.ts`, a non-empty `verifiedName`), otherwise `403 STAFF_KYC_REQUIRED`.
- The role Debug is not read only.
  `RoleGuard` with Debug as an entry role also guards `PUT /v1/userData/:id/merge` (account merge), `POST /v1/payout/retry`, `PUT /v1/log/financial/validity`, `POST /v1/payIn/poll`, `POST /v1/payIn/depositBalance`, `POST /v1/buyCrypto/:id/scorechain`, `POST /v1/buyFiat/:id/scorechain`, the ack and revert routes of `bank-processing` and `dashboard/support`, and the Arkade `onboard` route.
- `AuthService.generateUserToken` (`auth.service.ts`) mints a token of a role in `HardwareKeyRoles` (SuperAdmin, Admin, Compliance, Support, RealUnit, Marketing) only with the proof of a hardware key; without it, while the switch is on, the wallet signature gives the pending account token (role `Account`, claim `hardwareKeyUser`, 10 minutes).
  A staff wallet therefore never gets the Debug role from its signature alone; it gets `Account`, and the debug endpoint answers 403.
- `Debug` is not in `HardwareKeyRoles` (tier 2 of `docs/login-factor-policy.md`, "not built yet"): a wallet whose role is exactly Debug still gets its role token from the signature alone.
- `HardwareKeyService.getTargetUser` refuses every hardware-key route (status aside) for a user whose role is not in `HardwareKeyRoles` with `403 HardwareKeyNotRequired`.
  A Debug account can therefore neither register nor use a YubiKey today.
- `UserService.assertElevatedRoleAllowed` refuses to give a role of `ClearanceRelevantRoles` (Debug among them) to an account without a `verifiedName`.

What the platform does today: the runner executes `dfx.debug` with the task owner's stored wallet signature (ADR-110 section 2, `client.py`).
With a staff wallet that is now refused; with a Debug wallet it still works, but without any key: a stolen signature is the whole access, and it reaches the write routes above as well.
ADR-538 moves `dfx.debug` to the central executor (P4), which runs on the hub host and never on a runner device (D-538-2 as changed by the owner on 2026-12-16).

## Decision

### 1. Identity: one platform account, read only, separate from every person

- One production account (user data) of the DFX API with one wallet and one user, belonging to no person: no person's mail, no personal KYC, no referral, no customer route.
- **Backend prerequisite (decision D-1252-1).**
  The account must reach only the debug endpoint, and every token of it must carry the proof of its key.
  Options:
  - (a) A new role `DebugReader` that `support-debug.controller.ts` admits next to Debug (`RoleGuard(UserRole.DEBUG, UserRole.DEBUG_READER)`) and no other guard and no `additionalRoles` entry admits; it joins `HardwareKeyRoles`, `KycGatedRoles` and `ClearanceRelevantRoles`, and tier 1 of `login-factor-policy.md`.
    Effect: read only by construction, the key mandatory by the existing tier 1 code, nothing changes for persons and their Debug wallets.
  - (b) A per-account flag `hardwareKeyRequired` on user data (set only by a reviewed migration) that makes `RequiresHardwareKey` true for that account, with the role Debug.
    Effect: the key is mandatory, but the account still reaches every write route of Debug listed in Context.
  - (c) `Debug` joins `HardwareKeyRoles`.
    Effect: every person's Debug wallet needs a YubiKey from the deploy on, and the write routes stay reachable.
  - Recommendation: (a), because it implements the owner's decision ("read access", "own real YubiKey") without residual write access and without changing persons' logins.
    Each option is a new backend rule, not a bug fix, so the owner orders it; until it is deployed the platform account must not be used, and the `check` of section 4 refuses a token issued without a key.
  - Decided 2026-12-15 (order of the owner of 2026-12-14, passed on by the orchestrator): option (a), implemented in an open pull request of the DFX API's backend behind the service switch `debugReaderRole` (its line in the backend's `src/config/environments/<env>.ts`).
    Its activation in Staging and Production is a pull request of its own, one line per environment (`stg.ts`, `prd.ts`), that the owner orders.
- The wallet is a fresh EVM key generated offline by the owner for this purpose only; the platform stores only its sign-in signature (the first factor), as a platform secret record sealed to the central executor (ADR-538 section 5), never a person's record and never in a repository.
  The private key of the wallet stays offline with the owner and is needed only to renew the signature.
- Staff KYC clearance (`STAFF_KYC_REQUIRED`): the clearance is a non-empty `verifiedName` that only an identity-verified path or a reviewed migration sets; for a service account the code foresees "a non-personal designation" (`staff-kyc-clearance.ts`).
  The account gets the designation `DFX agent platform - dfx.debug read-only service account` through a reviewed migration of the DFX API's backend that names the account id, so no person's identity is attached and the clearance stays revocable by the same cron as every other.
- Order: the owner signs up the wallet (`GET /v1/auth/signMessage`, `POST /v1/auth/signUp`); the backend change of D-1252-1 is deployed, its switch `debugReaderRole` is activated, and the migration with the designation is deployed.
  Only then an API admin with a proven session sets the role (`PUT /v1/user/:id`, `RoleGuard(SUPPORT)`), because `assertElevatedRoleAllowed` refuses it before the designation.

### 2. Key: where it sits and how it signs

- **Host:** the YubiKey serves the central executor (ADR-538, D-538-2), which runs on the hub host since the owner's decision of 2026-12-16, and never sits in a runner device (E-62).
  The hub host is a vz VM on a Mac, so a plugged-in key would sit in that Mac, and vz guests have no general USB passthrough.
  Where the key is plugged in and how the central executor in the hub host's VM reaches it is open for the owner; the options are: the Mac signs on behalf of the guest over a local channel; a USB passthrough that the VM type would first have to offer; a network-attached signer.
  No step of this decision (section 4) runs until the owner has decided it.
  The hub application never uses it and stays blind to secrets ([A25](../KONZEPT.md#a-25)), but whoever controls the hub host reaches it as root on the executor's host does (section 5).
- **One executor holds the key:** ADR-538 allows more than one central executor, but the key serves one executor.
  The executor that holds it reports the capability `dfx_hardware_key` with its health, and the hub routes `dfx.debug` only to that executor.
  While it is down, `dfx.debug` answers `upstream_error` ("the platform's hardware key is not reachable", retryable) and nothing else signs in; the spare key of section 4 can be registered and plugged into a second executor's host to remove that single point.
  No second central executor now: by D-538-2 as changed on 2026-12-16 the central executor runs only on the hub host, and a second one would be a new decision of the owner (answered on 2026-12-16 by the orchestrator under the owner's delegation of that day).
- **Reach of the key:** the key never reaches a login VM, a login's container or a work VM.
  The central executor is the runner program as a process of the hub host's VM (ADR-538 section 1); how the signing reaches it from where the key is plugged in is the open question of the owner above.
- **The socket:** the central executor starts its own `ssh-agent` as its own service user, on a socket in a directory of that user with mode 0700, and loads only the YubiKey's slot 9a key into it with `ssh-add -s <libykcs11>`.
  ssh-agent serves only clients of its own uid (it refuses a peer with another uid whatever the file mode), so no group or second user can be given access; nothing listens on a network port, and no `ssh-add -c` confirmation is used, as nobody could confirm.
- **OpenSSH 10.1 or newer:** ssh-agent loads Ed25519 keys of a PKCS#11 token only from OpenSSH 10.1 (2025-10); Ubuntu 24.04 ships 9.6p1, which skips the key as an unsupported type.
  The host therefore must run OpenSSH 10.1 or newer (on Linux a newer distribution or a package of that version), checked by `ssh -V` in section 4.
- **Slot and algorithm:** what the backend checks at registration (`piv-attestation.ts`) is the key of slot 9a, Ed25519, generated on the YubiKey (attestation by f9 to a pinned Yubico root), firmware 5.7.0 or newer, PIN policy ONCE, touch policy NEVER, and the attested key equal to the signing key.
  Touch NEVER is what the backend demands and also the only policy an unattended reader can use; it means that whoever acts as the executor's user can sign without a touch (section 5).
- **PIN:** PIN policy ONCE asks for the PIN once per power-up of the PIV application.
  The PIN, the PUK and the management key are set by the owner at the key's setup (section 4) and are random; the PIN is stored only as a platform secret record sealed to the central executor (ADR-538 section 5), never in a repository, an environment file or a log.
  The executor hands the PIN to `ssh-add -s` through `SSH_ASKPASS` from memory (an askpass helper that reads one line from a pipe of the executor); the PUK and the management key are not on the host.
- **Unplugged or restarted:** a key loaded over PKCS#11 stays listed by the agent after the YubiKey is unplugged; only the signature fails then, with "The YubiKey did not sign (unplugged, or the agent must load the key again)".
  On that failure the executor removes and loads the provider once (`ssh-add -e <libykcs11>`, then `ssh-add -s <libykcs11>` with the PIN) and makes the proof once more; if that fails as well, `dfx.debug` answers `upstream_error` with the text (retryable), and nothing falls back to a signature-only sign-in.
  After a restart of the host or the executor the same load runs at start.
  Three wrong PINs block the PIV PIN, and only the owner with the PUK unblocks it: the executor uses the PIN at most once per load and reports a refusal, it never tries another.
- **Second key:** the owner registers a second YubiKey of the same setup, kept offline, so a lost or broken key does not stop the reads; adding a key is always free (backend "Stage 1"), and an admin revokes a lost one (`PUT /v1/hardwareKey/:id/revoke`).

### 3. Flow of `dfx.debug`

- `dfx.debug` becomes an operation of the central executor that holds the key (P4, section 2).
  The session, the work VM and the runner devices see neither the signature nor a token, as today.
- **Session token per executor, not per request:** the executor signs in (`POST /v1/auth/signIn` with the platform signature), gets the pending token, and `hardware_key.prove` makes the proof (status, the account's active PIV key in the agent, challenge, the message check, `ssh-keygen -Y sign` through the socket, verify), which gives the role token with the claim `hardwareKey` for 12 hours.
  It keeps the role token in memory only (never in a record, an event or the database) and renews it with `hardware_key.prove` from the role token itself when less than 30 minutes are left or on a 401: the API answers `Done` for a proven token and takes it as the session of a new proof (`getTargetUser`), so the renewal needs no new first factor while the key works.
  A restart of the executor starts with a new sign-in.
- **What is signed:** `hardware_key` signs only a message in the namespace of its purpose whose first line names that purpose, whose `api:` line is exactly the configured API URL and whose `account:` and `user:` lines are those of the session's own token; anything else is refused before the agent is asked.
- **Queries:** unchanged: the same DTO, the same formal checks and bounds (ADR-110 sections 4 and 6), the same allowlist on the server, no write.
  Who may use it changes (ADR-110 section 3): with the platform's own account, the release of a person's credential no longer applies; the operation is open to the tasks of workgroups an admin of the organization releases for production reads (the same release as `loki.query`), and every use is audited.
- **Audit:** every query writes `dfx.read` as today, with the platform account's record as target instead of a person's; every proof writes a new audit action `dfx.key_login` (time, key id from the token, outcome, never a token, a challenge or a signature).
  On the API side every proof is a row of `hardware_key_login` (key, account, role, IP).

### 4. What the owner does by hand

1. Check the central executor's host, the hub host since 2026-12-16 (D-538-2): it must be always on, with an OpenSSH of 10.1 or newer.
   Where the key is plugged in and how the executor in the hub host's VM reaches it is open for the owner (section 2, "Host"); no step of this section runs until that is decided.
   The hub host is a Lima VM (`vmType: vz`, aarch64, a Linux guest from Lima's `docker-rootful` template with Docker rootful, 8 CPU, 16 GiB) on a Mac Studio M3 Ultra running macOS, with Lima 2.3.0 on the Mac that runs it (the operator's infrastructure records).
   The operator measures the exact releases with `cat /etc/os-release` inside the hub host and `sw_vers` on that Mac ([central-executor.md](../runbooks/central-executor.md)).
   The commands of steps 5 to 8 are an example for a Linux host on x86_64 (the path of `libykcs11` and the packages differ on another system, also on the aarch64 guest of the hub host).
2. Buy two YubiKey 5 series keys with firmware 5.7.0 or newer (`ykman info` shows the firmware), one for the host and one as the offline spare.
3. On an offline machine, for each key, set a random PIN, PUK and management key (`ykman piv access change-pin`, `change-puk`, `change-management-key --generate --protect`).
   Then generate the slot 9a key on the key with `ykman piv keys generate --algorithm ED25519 --pin-policy ONCE --touch-policy NEVER 9a 9a.pub.pem` and give it a certificate with `ykman piv certificates generate --subject "CN=DFX agent platform dfx.debug" 9a 9a.pub.pem`.
4. Generate the platform wallet offline and sign its sign-in message (`curl -s "https://api.dfx.swiss/v1/auth/signMessage?address=<address>"`), then sign up with it and note the account id it gets.
   Order the backend migration that gives that account the KYC designation of section 1, and, once the backend change of D-1252-1 is in Production, the activation pull request of `debugReaderRole`, one line per environment (`stg.ts`, `prd.ts`).
   After both are deployed, ask an API admin to set the role `DebugReader` on that user (`PUT /v1/user/:id`).
5. This step runs only after the owner has decided where the key is plugged in and how the executor in the hub host's VM reaches it (section 2, "Host"; open decisions).
   Then plug the host key in where that decision says, so that it serves the central executor; install `yubikey-manager`, `ykcs11` and OpenSSH 10.1 or newer (`ssh -V` must show `OpenSSH_10.1` or later).
   As the executor's service user, start the agent and load the key: `ssh-agent -a "$HOME/.dfx-hk/agent.sock"` and `SSH_AUTH_SOCK="$HOME/.dfx-hk/agent.sock" ssh-add -s /usr/lib/x86_64-linux-gnu/libykcs11.so` (it asks for the PIN); `ssh-add -L` must list one `ssh-ed25519` key.
6. Register the key for the platform account, on that host and as that user, with the signature on standard input: `printf '%s\n' "$SIGNATURE" | python -m agent_runner.dfxdebug.key_check enroll --api-url https://api.dfx.swiss/v1 --address <address> --sock "$HOME/.dfx-hk/agent.sock"`.
   Repeat with the spare key plugged in instead (`ssh-add -e` and `-s` of the provider), then put the spare away offline.
7. Store the signature and the PIN as platform secret records of the central executor (the command of P4; until P4 is built, the platform keeps no production read access).
8. Check that it works: `printf '%s\n' "$SIGNATURE" | python -m agent_runner.dfxdebug.key_check check --api-url https://api.dfx.swiss/v1 --address <address> --sock "$HOME/.dfx-hk/agent.sock"` must print `role=DebugReader hardwareKey=<id> expires=<time>` and `debug query ok: asset count=<n>`.
   Unplug the key and run it again: it must fail with "The YubiKey did not sign (unplugged, or the agent must load the key again)"; plug it in, load the provider again (`ssh-add -e`, then `-s`) and the check passes again.

### 5. Threats

| Threat | Today (stored wallet signature) | With the platform's key |
| --- | --- | --- |
| Stolen signature (backup, record, log) | Debug access with its write routes, from anywhere, as long as the signature is valid | Only the pending account token; the role needs the key, which serves only the central executor |
| Root on the executor's host, key reachable from it | Takes the opened signature and uses it from anywhere, also later | Makes proofs, copies a role token (bearer, at most 12 h) and reads the PIN from memory |
| Attacker on the hub host | Nothing new (the hub never sees the signature) | As the row above: the hub host is the executor's host since 2026-12-16 |
| Attacker on a runner device or in a work VM | Today the runner opens persons' signatures (removed by P4) | Nothing: no key, no socket, no signature |
| Theft of the YubiKey | - | Needs the PIN as well (three tries, then blocked); an admin revokes the key |
| Misuse of the account beyond reads | Debug reaches the write routes listed in Context | None with option (a) of D-1252-1: the role reaches only the debug endpoint |

The second row in detail: root on the central executor's host already reaches every credential of the platform (ADR-538 section 8, "Compromised central executor").
With the key, root can make proofs while it is on the host and the key is reachable from it, and can read the PIN from the executor's memory; it cannot take the private key off the YubiKey.
It can also copy out a role token and use it from anywhere until it expires (12 hours) or the key is revoked (the API refuses tokens of a revoked key within 45 seconds, `docs/hardware-key-login.md`, "Revoked key").
Compared with today, a stolen secret alone no longer gives access, and every proof leaves a `hardware_key_login` row and a `dfx.key_login` audit entry that an admin sees.

Mitigations on the API side: a role that reaches only the debug endpoint (D-1252-1 option (a)), the allowlist of the endpoint and its daily limit of persons read (`PII_READ_LIMIT`), revocation of the key by an admin (ending its tokens within 45 seconds) and of the KYC clearance by the cron.
Mitigations on the platform side: the key serves only the hardened central executor (where it is plugged in and how the executor in the hub host's VM reaches it is open, section 2, "Host"), the agent reachable only by the executor's own user, the audit on both sides, and the spare key offline.

## Consequences

- No production read by the platform until the backend change of D-1252-1 is merged and deployed and its switch activated, P4 moves `dfx.debug` to the central executor, and the owner has done section 4.
- The persons' `dfx_debug` records (ADR-110 section 2) are no longer used by the platform once P4 runs with the platform account; `agent-platform credentials set-dfx-debug` stays until then.
- Built by this pull request: `agent_runner.dfxdebug.hardware_key` (the proof, its renewal and the registration through an ssh-agent socket, with the message check) and `agent_runner.dfxdebug.key_check` (the owner's `enroll` and `check` of section 4), with tests against a double of the API and a real ssh-agent.
  The executor's reload on a failed signature, the routing capability `dfx_hardware_key` and the audit action `dfx.key_login` are part of P4.

## Open decisions

- **D-1252-1** The backend change of section 1: decided 2026-12-15, option (a), implemented in an open pull request of the DFX API's backend.
- **D-538-2 (naming)** Which machine is the central executor's host.
  Decided by the owner on 2026-12-16: the hub host.
  This decides the executor's host only, not where the key is plugged in (next entry).
- **Place of the key (open)** Where the host key is plugged in and how the central executor in the hub host's VM reaches it (section 2, "Host"): the Mac signs on behalf of the guest over a local channel; a USB passthrough that the VM type would first have to offer; or a network-attached signer.
  Open for the owner; step 5 of section 4 and the steps after it run only after that decision.
