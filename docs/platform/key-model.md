# Key model

Status: binding description of the state on `develop` (KOR-54, 2026-11-24), with the gaps that the cryptography
packages close.
It answers [concept §5 point 5](KONZEPT.md#k-5-b5) ("key derivation, release and device distribution
are still to be defined technically"), [§13 point 1](KONZEPT.md#k-13-1), the open question of
[idea 30](KONZEPT.md#k-idee-30) ("inheritance of rights, key distribution and revocation need a concept") and the
"key model" of [§16 point 7](KONZEPT.md#k-16-b7) in one place.

**What this document is.**
The formats, labels, flows and verification rules are in
[04-crypto.md](spec/04-crypto.md) and the ADRs it names; this document does not repeat them.
It says, closed over
every principal: who holds which key, which scope a principal receives when, how each case of revocation and rotation
works, what stays with a principal that has read something, where plaintext lies, and what the hub sees.
Each rule has
an ID `KM-NN` and names the shared test vectors (or, for a rule that only one component enforces, the tests) that pin
it in [§9](#9-rules-and-their-evidence). [§10](#10-concordance-with-the-concept) maps every place of the concept and
every rule of the client to this document; [§11](#11-gaps-and-the-requirements-on-the-follow-up-packages) gives the
gaps with the exact requirement on the package that closes them and the decisions this comparison leaves open.

**Checked by** `tests/platform/test_key_model.py`: every rule names evidence that exists (a vector of
`contracts/vectors/` by file and name, a test by file and test name, or a gap with its package), every concept anchor of
[KONZEPT.md](KONZEPT.md) – every section, idea, rule and interpretation and the key-bearing points of §1, §3, §5, §8,
§13 and §16 – appears in the concordance, every concordance row points to a section or rule of this document and its
status agrees with the rules it cites, and every gap package has its requirement section.
A rule that is added later
must bring its evidence (rule E-19 of the client: a gap is closed with a check that keeps it closed).

Terms: *scope key* = a 32-byte key with an epoch (`OK_e`, `WK_e`, `CK_e`; [04 §2](spec/04-crypto.md#2-key-inventory));
*wrap* = an HPKE seal of one scope epoch to one recipient's X25519 key, signed by the wrapper; *holder* of an epoch =
whoever can open it; *entitled* = the verified log makes a principal a reader of that scope now.

## 1. Principals

- Principal: **Human user** (optionally with the root-signed platform role `inviter`)
  - Identified by: user ID (UUIDv7), registered identity `pub{kem,sig}`, passkeys
  - Own long-term keys: user identity (X25519 + Ed25519) in the identity bundle
  - Acts through: browser sessions, its agent
  - Built: yes
- Principal: **Browser session** of a user
  - Identified by: P-256 session key in a 12 h session certificate signed by a passkey assertion
  - Own long-term keys: the session key; it holds the user's unlocked identity in memory while the tab is open; a **remembered browser** also keeps it at rest under a non-extractable IndexedDB key (`persist/device-key`, [06 §3.3](spec/06-web.md#33-prf-required-prf_missing-guidance))
  - Acts through: the user's identity
  - Built: yes
- Principal: **Execution device** – org device (enrolled by an org invitation) or platform device (certified by the platform root)
  - Identified by: device ID, `pub{kem,sig}` in the membership log (org device) or the platform log (platform device)
  - Own long-term keys: device identity (X25519 + Ed25519), runner storage key derived from it
  - Acts through: the runner; the sessions it runs
  - Built: yes
- Principal: **Sign-in method** of a user ([E-55](KONZEPT.md#e-55), [ADR-563](adr/563-one-account-model.md); specified, AUTH-02 … AUTH-07)
  - Identified by: method ID, kind `passkey`, `password` or `key`
  - Own long-term keys: a passkey (PRF, or without PRF a passphrase), a password, or an access key (X25519 + Ed25519); each has its own slot of the one identity
  - Acts through: browser sessions of any method; an access key may sign requests itself (`key.<hex>`)
  - Built: no (passkey only)
- Principal: **Agent of the user** (main orchestrator, [idea 34](KONZEPT.md#k-idee-34), [ADR-056](adr/056-delegated-agent-access.md))
  - Identified by: agent ID (key ID `agent.<hex>` at the hub), a sub-principal of kind `agent` with its user as parent in every log of the user ([ADR-082](adr/082-agent-own-identity.md)); any number per user, each with its own keys and certificate, added `alongside` ([ADR-432](adr/432-any-number-of-orchestrators.md))
  - Own long-term keys: agent key pair = its identity (X25519 opens its wraps, Ed25519 signs requests, entries, events, wraps, records); a delegation certificate by the user's identity; the registering agent of an account without a person holds the account's identity ([E-27](KONZEPT.md#e-27))
  - Acts through: its own identity with its user's rights
  - Built: yes (local); on DFX hardware: in the session VM under the account `agent-orch` (KM-41)
- Principal: **Platform session** (a Claude Code session, its subagents)
  - Identified by: session ID, bearer session token inside the VM
  - Own long-term keys: **none**
  - Acts through: the device that runs it (device-signed events, operations and reads)
  - Built: yes
- Principal: **Work, test and browser VM** ([E-08](KONZEPT.md#e-08), ideas [27](KONZEPT.md#k-idee-27), [28](KONZEPT.md#k-idee-28))
  - Identified by: VM ID
  - Own long-term keys: none (no scope key, no platform credential; the one exception: the vault items the owner released for that task (ADR-904 decision 3, ADR-101 section S1c: one task, at most 8 hours, in a tmpfs for the job that names them, masked in its output); an SSH key so released never enters it, a job gets only an agent connection to the device that holds it, ADR-101 section S1d)
  - Acts through: platform operations of its session
  - Built: work VM yes; test/browser VM: KOR-43, KOR-44
- Principal: **Platform root** (operator)
  - Identified by: compiled public key
  - Own long-term keys: Ed25519 platform root, offline
  - Acts through: root-signed platform-log entries and operator requests
  - Built: yes
- Principal: **Hub**
  - Identified by: its response key
  - Own long-term keys: Ed25519 response key (signs responses only)
  - Acts through: –
  - Built: yes
- Principal: **Invitation holder** (transient)
  - Identified by: `invite_id`
  - Own long-term keys: none: the 16-byte code derives `package_key` and `sk_inv`
  - Acts through: proof of the code at the lookup of an org invitation, registration, accept or enrollment
  - Built: yes
- Principal: **Support person** ([idea 29](KONZEPT.md#k-idee-29), [ADR-096](adr/096-support-release.md))
  - Identified by: user ID with the root-signed platform role `support`, bound to the root certification of its identity keys (`user_certify`)
  - Own long-term keys: its user identity (passkey, PRF)
  - Acts through: its own identity, in person only (its agent is no support principal: a defect to be opened, [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) D9)
  - Built: yes
- Principal: **Community member** ([E-20](KONZEPT.md#e-20))
  - Identified by: the user
  - Own long-term keys: the user identity; community key `CMK_e`
  - Acts through: the user's identity
  - Built: designed in KOR-26 (not on `develop`)

**One account model ([E-55](KONZEPT.md#e-55), [ADR-563](adr/563-one-account-model.md); built by AUTH-02 … AUTH-07).**
The rows "Human user" and "Agent of the user" describe the built state.
ADR-563 supersedes the distinction they draw:
the principal is the **user** (an account), whoever or whatever operates it, with any of its sign-in methods; "the
registering agent of an account without a person" becomes the holder of an access key of that account (KM-46, KM-50),
and "Agent of the user" means only the delegated agent.

A **subagent** is a platform session like its parent ([A1](KONZEPT.md#a-1)): same workgroup, same device (or a device with room when the parent's device has none or is strained,
[ADR-631](adr/631-a-task-moves-off-a-device-short-of-room.md) section 7, always since [ADR-1284](adr/1284-the-least-strained-device-first.md)), same rights, no keys.
While the hub switch `child_anywhere` is on (`src/agent_hub/features.json`, gap V5 of [ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md)), its device is the first usable one with room in the one order of every candidate, its parent's judged like any other; with none it waits without a device or its request is denied (gap V5).
The preference for its parent's device while the switch is off is today's state, an open deviation of [E-78](KONZEPT.md#e-78) (sharpened 2026-12-22) that ML-17 of [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) ends, never a rule.
A **human that instructs another user's session** ([idea 36](KONZEPT.md#k-idee-36)) acts with its own
identity (its prompt is an event signed by itself); the session reads with the rights of the task owner
([§8](#8-reading-across-workgroups)).

## 2. Keys per principal

- Key: PRF output `prf_i`, `KEK_i`
  - Holder: browser, per passkey and login; bound to the relying-party ID (a domain change loses every passkey slot, [ADR-004](adr/004-invitation-identity-without-keys-file.md))
  - At rest: memory only
  - Never at: hub, device, agent
- Key: Recovery code, `KEK_rec`
  - Holder: the user (written down); browser at use
  - At rest: –
  - Never at: hub (only `recovery_id`)
- Key: User identity (private)
  - Holder: browser memory after unlock; the agent of an account without a person (it is the account's holder; with ADR-563: the client of any sign-in method after unlock, the access-key holder included)
  - At rest: hub: only sealed bundle slots (passkey, recovery); **a remembered browser**: IndexedDB under a non-extractable key; **the agent tool of an account without a person**: its state holds the sealed identity and the handover secret next to the agent key
  - Never at: device, VM, the agent of a person (since ADR-082; agents paired before are converted and delete their copy)
- Key: Browser session key
  - Holder: browser
  - At rest: IndexedDB, non-extractable
  - Never at: anywhere else
- Key: Support person's wraps of a released `WK_e` ([ADR-096](adr/096-support-release.md))
  - Holder: the person (its own identity)
  - At rest: wraps at the hub, sealed to the key of its root certification
  - Never at: `OK`, any `CK`, an unreleased workgroup
- Key: Device identity, storage key
  - Holder: the runner of that device
  - At rest: `keys/device.key` 0600; storage key derived, memory only
  - Never at: hub (public keys only), VM
- Key: Agent key
  - Holder: the agent tool on the user's computer
  - At rest: login keychain or 0600 file
  - Never at: hub (public keys only)
- Key: `OK_e`
  - Holder: org members; devices assigned to any workgroup of the org ([ADR-007](adr/007-devices-receive-org-key.md))
  - At rest: wraps at the hub; runner storage-key encrypted
  - Never at: hub in clear, VM
- Key: `WK_e`
  - Holder: members of the workgroup; **every org admin** (inherited read, [ADR-058](adr/058-admins-read-every-workgroup.md)); devices assigned to the workgroup; **every support person while the workgroup is released to support** (every epoch, [ADR-096](adr/096-support-release.md))
  - At rest: as above
  - Never at: hub in clear, VM
- Key: `CK_e` (per user)
  - Holder: the user; devices assigned to a workgroup in which the user has **explicit** access, in orgs the user joined by its own entry ([ADR-060](adr/060-direct-admission-of-existing-accounts.md))
  - At rest: as above
  - Never at: hub in clear, VM; admins of other users
- Key: Derived keys `k_event`, `k_cred`, `dk_e` (and, with KOR-33, `k_ctx`, `pk_e`)
  - Holder: whoever holds the scope key
  - At rest: transient
  - Never at: hub
- Key: Platform root (private)
  - Holder: operator, offline
  - At rest: operator file
  - Never at: hub, devices, browsers (public key compiled in)
- Key: Hub response key
  - Holder: hub
  - At rest: hub environment
  - Never at: –
- Key: Model and GitHub credentials (values)
  - Holder: execution device while in use; guest memory of a running session (model credential only).
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (E-62): the central executor while in use; from P3 the guest holds a session grant, no model credential
  - At rest: `CK`-encrypted records at the hub; never on disk in clear
  - Never at: hub, VM disk
- Key: Operator GitHub token ([ADR-053](adr/053-operator-github-account.md); the operator's subscriptions are records of the row above since 2026-12-27, [ADR-538](adr/538-a-runner-is-only-hardware.md) section 5a)
  - Holder: platform device only (target of [ADR-538](adr/538-a-runner-is-only-hardware.md), E-62: a record sealed to the central platform key, used by the central executor only; the file ends with the strip, P6)
  - At rest: 0600 file of the runner account; this row describes the state built today
  - Never at: hub, org devices, browsers

## 3. Scopes

- Scope: Organization
  - Key: `OK_e`
  - Protects: org profile, workgroup names, member and device profiles, org whiteboard
  - Readers (entitlement): members; devices assigned to ≥ 1 workgroup
  - Writers: admins (member: its own profile)
- Scope: Workgroup
  - Key: `WK_e`
  - Protects: prompts, session output, tool and file events, terminal, task titles, workgroup and task whiteboards, operation parameters and results, workgroup settings (except the merge constraints below), platform reads, the names a support person needs (`support.info`)
  - Kept in the clear at the hub: of the workgroup settings, the four merge criteria (`passed_verdicts`, `verdict_profile`, `checks_green`, `github_approvals`), `separate_duties` and up to 100 protected-branch patterns of the newest settings event, in `hub.wg_merge_constraints`, published by a person with `wg:write` after each save.
    Why: the owner ordered on [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) D-7 that the hub applies every workgroup's own constraints to its own merges and never weaker ones, and the hub cannot apply what it cannot read.
    The ADR-1316 amendment of D-7 and the [ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) amendment, both of 2026-12-19, decide it; every other setting stays sealed
  - Readers (entitlement): explicit read/write members, members on the default workgroup, every admin (read), assigned devices, the support roster while released (ADR-096)
  - Writers: explicit `write` members; assigned devices for device kinds; support persons under a `write` release for prompts and the workgroup whiteboard
- Scope: Credentials
  - Key: `CK_e` of one user
  - Protects: that user's credential records (GitHub, API key, Claude subscription, mailbox)
  - Readers (entitlement): the owner; devices assigned to a workgroup with the owner's explicit access, in consented orgs
  - Writers: the owner; an eligible device acting on the owner's device request
- Scope: Dedupe
  - Key: `dk_e` from `WK_e`
  - Protects: operation fingerprints (opaque tags)
  - Readers (entitlement): `WK_e` holders
  - Writers: assigned devices
- Scope: Context objects (KOR-33, not on `develop`)
  - Key: `k_ctx` from `WK_e`, per object
  - Protects: session context checkpoints, PR → task tags
  - Readers (entitlement): `WK_e` holders (a restoring device must be assigned to the workgroup)
  - Writers: the authoring device
- Scope: Community (KOR-26, not on `develop`)
  - Key: `CMK_e`
  - Protects: community messages and display names
  - Readers (entitlement): every user, by anonymous key request
  - Writers: every user

There is no key per task or per session: a task's content is workgroup content (the hierarchy is only organization →
workgroup → task, [Grundprinzip](KONZEPT.md#k-gp)).

## 4. Who receives which scope, when

- Trigger (log entry or action): Registration ([04 §5.1](spec/04-crypto.md))
  - Receives: the user: `CK_1` (created once per user, here)
  - Delivered by: self-wrap in `register/finish`
- Trigger (log entry or action): Private org genesis
  - Receives: founder: `OK_1`, `WK_1` of the default workgroup
  - Delivered by: self-wraps in the genesis batch
- Trigger (log entry or action): `accept` of a user invitation
  - Receives: invitee: current `OK`, `WK` of the invited and the default workgroup; the org's eligible devices become due for the invitee's `CK`
  - Delivered by: sealed package (AES-GCM under the code's `package_key`, not a wrap); later epochs by catch-up; own self-wraps; `CK` by catch-up from the invitee's clients
- Trigger (log entry or action): `accept` of an admin invitation
  - Receives: as above (the package carries no inherited keys)
  - Delivered by: the other workgroups by catch-up after the visible accept ([ADR-058](adr/058-admins-read-every-workgroup.md))
- Trigger (log entry or action): `admit` (direct admission, [E-18](KONZEPT.md#e-18))
  - Receives: subject: current `OK`, default `WK`, listed `WK`; **no** device of this org becomes due for the subject's `CK`
  - Delivered by: admitting batch (must wrap `OK` and default `WK`); rest by catch-up
- Trigger (log entry or action): `grant`
  - Receives: subject: current `WK` (older on request); with the first explicit access in a workgroup with devices, those devices become due for the subject's `CK`
  - Delivered by: granting batch or catch-up
- Trigger (log entry or action): `role` → admin
  - Receives: new admin: every epoch of every workgroup it reads by inheritance and every epoch of the organization's credential key (KM-35; never `CK` of others)
  - Delivered by: appointing batch, then catch-up of all epochs; the organization's credential key by catch-up alone
- Trigger (log entry or action): `wg_create`
  - Receives: creator, every admin, granted members: `WK_1`
  - Delivered by: the creating batch (refused without these wraps)
- Trigger (log entry or action): `device_assign` (and `accept` of a device invitation)
  - Receives: device: `WK` of the workgroup, `OK`; the `CK` of every user with explicit access there in an org that user joined by its own entry – the assigning user's own `CK` only under that condition
  - Delivered by: assigning batch / package; other `CK` by catch-up from the owners' clients or from devices already eligible for them
- Trigger (log entry or action): Pairing of the user's agent (`agent_add` in every log of the user, [ADR-082](adr/082-agent-own-identity.md))
  - Receives: agent: every epoch of every scope its user reads and the user's `CK` (KM-40)
  - Delivered by: the confirming batches (wraps of every epoch the browser holds), later epochs by catch-up from any holder
- Trigger (log entry or action): Passkey added / recovery
  - Receives: the new passkey slot of the same identity
  - Delivered by: browser upload after a PRF login
- Trigger (log entry or action): "Remember this browser"
  - Receives: the browser profile: a local copy of the identity
  - Delivered by: IndexedDB, never sent
- Trigger (log entry or action): Platform session started
  - Receives: nothing: the device decrypts and gives the VM plaintext of its own workgroup only
  - Delivered by: runner
- Trigger (log entry or action): Community (KOR-26)
  - Receives: every user: `CMK_e`
  - Delivered by: anonymous key request served by any holder
- Trigger (log entry or action): `support_grant {wg, access}` ([ADR-096](adr/096-support-release.md))
  - Receives: every person of the support roster: every epoch of that `WK` (never `OK`, never `CK`); a person who joins support later gets the existing releases
  - Delivered by: the releasing batch (wraps of every epoch the releasing client holds), then catch-up from any holder (browsers, devices, agents)

**Catch-up** ([04 §5.11](spec/04-crypto.md#511-catch-up-wrapping)) is what makes all of this work without anybody
online: every holder (browser on sync, device on reconcile) wraps for every entitled recipient that has no wrap yet,
as far as rules W1/W2 allow; the hub stores only what W3 allows in its own log state, and each recipient checks again.

## 5. Revocation and rotation, case by case

The general rule: losing the right to **read** a scope puts that scope into the rotation set
`R(before, after, subject)` ([04 §4.7](spec/04-crypto.md#47-membership-log)); the triggering entry, one `rotate` per
element of R and the wraps of the new epochs for every remaining reader go to the hub in **one** batch, which the hub
refuses otherwise.
Losing only the right to write rotates nothing (the reader rule E5 refuses the writes).
Rotation
protects what is written **after** it; what a principal read before stays with it ([idea 30](KONZEPT.md#k-idee-30),
last sentence) – the client says so where it matters.

- Case: Member removed
  - Rotates: `OK`; every `WK` it could read (incl. by inheritance)
  - Who: the removing admin, same batch
  - What the revoked principal keeps: everything read and every old epoch it held
- Case: Member leaves
  - Rotates: same, as `pending`
  - Who: remaining admins/writers in the background
  - What the revoked principal keeps: same
- Case: `ungrant`
  - Rotates: that `WK` (not if the member still reads it as admin)
  - Who: admin, same batch
  - What the revoked principal keeps: same, for that workgroup
- Case: Admin demoted (`role` → member)
  - Rotates: every `WK` it read only by inheritance
  - Who: the demoting admin; self-demotion: `pending`
  - What the revoked principal keeps: same
- Case: Device unassigned from one of several workgroups
  - Rotates: that `WK`
  - Who: admin, same batch
  - What the revoked principal keeps: that workgroup's plaintext and keys already on the device
- Case: Device unassigned from its last workgroup / removed
  - Rotates: that `WK` and `OK`
  - Who: admin, same batch
  - What the revoked principal keeps: plaintext and keys already on the device
- Case: Device loses eligibility for a user's `CK`
  - Rotates: `CK` of that user (never in R, **not atomic**: until the owner's browser is online the old `CK` stays current)
  - Who: the owner's browser (re-encrypts the records)
  - What the revoked principal keeps: old credential values
- Case: Platform device decertified
  - Rotates: as unassignment in every org that uses it
  - Who: next admin browser (`rotation_pending`); the hub refuses the device at once
  - What the revoked principal keeps: as unassignment
- Case: `org_platform_access` withdrawn ([ADR-026](adr/026-platform-device-entitlement.md))
  - Rotates: nothing: existing platform-device assignments stay until an admin unassigns them (then as unassignment)
  - Who: admin
  - What the revoked principal keeps: until unassigned: everything it is assigned to
- Case: `user_decertify`
  - Rotates: nothing: it ends the identity anchor for **new** admissions; memberships stay
  - Who: operator
  - What the revoked principal keeps: –
- Case: `wg_archive`
  - Rotates: nothing: readers keep reading the archived workgroup
  - Who: –
  - What the revoked principal keeps: –
- Case: Invitation revoked
  - Rotates: nothing
  - Who: –
  - What the revoked principal keeps: **if the code leaked and its package was looked up before the revocation**: the package epochs (`OK`, `WK` of the invited and default workgroup) until the next rotation of those scopes – [decision D2](#decisions-for-the-orchestrator)
- Case: Agent revoked or replaced
  - Rotates: every scope it read (= its user's), in the removing or replacing batch of every log; afterwards the user's `CK`
  - Who: the user's client (browser or active agent), the agent itself as `pending`, an admin
  - What the revoked principal keeps: everything read and every old epoch it held; an agent paired before ADR-082 also a copy of the user's identity it may have made (no rekey); under equal rights it may have replaced the recovery code or registered a passkey through recovery (the user checks the passkey list)
- Case: Remembered browser forgotten
  - Rotates: nothing: "Forget" deletes the local key; it works only on that browser
  - Who: the user, on that browser
  - What the revoked principal keeps: a lost or stolen remembered browser keeps the identity: as a leaked identity (next row)
- Case: Leaked user identity (lost unlocked device, remembered browser, a passkey or recovery code used by somebody else, the agent's copy)
  - Rotates: **nothing exists today**: identities do not rotate
  - Who: –
  - What the revoked principal keeps: everything the identity can open and sign, now and later – [gap KOR-57](#kor-57--own-identity-of-the-agent-real-revocation-orchestrator-on-dfx-hardware) point 5
- Case: Passkey removed
  - Rotates: nothing: the slot is deleted; the identity stays
  - Who: the user
  - What the revoked principal keeps: – (if the passkey was compromised before: as a leaked identity)
- Case: Recovery code replaced
  - Rotates: nothing: the slot is resealed
  - Who: the user
  - What the revoked principal keeps: – (if the code was used by somebody else: as a leaked identity)
- Case: All passkeys and the code lost
  - Rotates: the identity is lost; an admin removes and re-invites (rotation as removal)
  - Who: admin
  - What the revoked principal keeps: –
- Case: Admitted without consent ([ADR-060](adr/060-direct-admission-of-existing-accounts.md))
  - Rotates: – (no device of that org was due for the user's `CK`)
  - Who: –
  - What the revoked principal keeps: –
- Case: Platform root lost or compromised
  - Rotates: no rotation path: a new root needs a new build and new certifications ([ADR-023](adr/023-platform-root-key.md), runbook `platform-root-key.md`)
  - Who: operator
  - What the revoked principal keeps: a compromised root can certify devices and identities until the new build is everywhere
- Case: Hub response key replaced
  - Rotates: org devices take it from the next invitation package; platform devices pinned it on first use from `/v1/config`
  - Who: operator
  - What the revoked principal keeps: – ([gap KOR-55](#kor-55--trust-anchor-of-the-runner) point 4)
- Case: Support release revoked (`support_revoke`, [ADR-096](adr/096-support-release.md))
  - Rotates: that `WK` (always, computed from the org log alone)
  - Who: the revoking admin or writer, same batch
  - What the revoked principal keeps: everything read and every epoch it held
- Case: Person leaves support (`role_revoke support`, `user_decertify`)
  - Rotates: every released `WK` whose current epoch was wrapped to the person (`rotation_pending`, derived by the hub from its stored wraps)
  - Who: the next admin or writer client in the background; the hub refuses the person at once
  - What the revoked principal keeps: as above; a hub that withholds the role end and still serves the person is the residual of ADR-096 §3 (as for decertified devices)

Old epochs are never deleted and never re-encrypted: a removed principal with a copy of the hub's ciphertexts can
open what it could open before, never what is written after the rotation.

## 6. Where plaintext lies

- Place: Browser (open tab)
  - Plaintext of: everything the user can read, after unlock; a remembered browser keeps the identity at rest
  - Why: the user reads it
- Place: The user's computer with the agent tool
  - Plaintext of: everything the user can read (the agent receives every scope of its user, KM-40)
  - Why: [E-04](KONZEPT.md#e-04), [A3](KONZEPT.md#a-3)
- Place: Execution device (runner)
  - Plaintext of: every scope of every workgroup assigned to it, the org scope, the credentials of eligible users, the operator's tokens on platform devices;
    at rest under the storage key, in memory in clear (target of [ADR-538](adr/538-a-runner-is-only-hardware.md), E-62: a runner device of the platform holds no credential and no operator token from P6 and no organization or workgroup scope from P7 - the central executor holds them; this row describes the state built today)
  - Why: the device executes ([§5 point 4](KONZEPT.md#k-5-b4), [A7](KONZEPT.md#a-7))
- Place: Session VM (guest)
  - Plaintext of: its own workgroup's content that the runner hands over, the model credential of running sessions in memory (target of ADR-538, E-62: from P3 a session grant and the boot key instead of the model credential, from P7 the content sealed under the session keys of its own sessions, which the runner cannot read);
    no content of other workgroups (since [E-72](KONZEPT.md#e-72) point 2C a session reads only its own workgroup and the organization level, [§8](#8-reading-across-workgroups)); with KOR-57 on DFX hardware the orchestrator session's own agent key and everything its user can read
  - Why: the session works on it
- Place: Work, test and browser VM
  - Plaintext of: what the session copies into it (no keys, no platform credentials; the one exception: the vault items the owner released for that task (ADR-904 decision 3, ADR-101 section S1c: one task, at most 8 hours, in a tmpfs for the job that names them, masked in its output); an SSH key so released stays on the device, the job gets only its agent connection, ADR-101 section S1d)
  - Why: [E-08](KONZEPT.md#e-08), [E-09](KONZEPT.md#e-09)
- Place: Model provider, GitHub
  - Plaintext of: prompts and code the session sends
  - Why: inherent, the user's choice of access
- Place: Telegram (the user's own bot of the hosted orchestrator)
  - Plaintext of: the texts of the orchestrator's conversation in the chats the user linked, both ways, and the voice messages the linked accounts send ([ADR-835](adr/835-telegram-voice-messages-and-files.md));
    the bot token stays in the `CK`-sealed `telegram_bot` record and the executing device's memory, which also handles the chat texts in plaintext and downloads a linked account's voice messages with the token (`getFile` and the download), carrying the audio in memory, for the one hand-over only, to the orchestrator's guest, which transcribes it offline;
    the transcript becomes the prompt (ADR-538 already places the bridge, its token and `telegram.link` at the central executor, only their package step (a §2 row and an entry in P4) waits for the owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
    the chat texts are session content under ADR-538 §4a / P7, D-538-3; open deviation, ADR-706)
  - Why: the user's choice after the notice that bot chats are not end-to-end encrypted ([ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md)); no new key, no new key holder
- Place: Hub
  - Plaintext of: nothing confidential of a workgroup's scope ([§7](#7-what-the-hub-sees)), and the pull requests of the core repositories ([E-83](KONZEPT.md#e-83));
    every GitHub webhook delivery it accepted, whole, with the texts and code excerpts it carries, for every repository (`hub.github_delivery_raw`, [E-94](KONZEPT.md#e-94), ADR-1937 section 4.4)
  - Why: [§5 point 2](KONZEPT.md#k-5-b2), changed for GitHub's deliveries by [E-94](KONZEPT.md#e-94) (the owner's decision of 2026-12-21: "Vollständig im Klartext")

Assigning a device to a workgroup (or, with KOR-41, to the whole organization) therefore gives **that device** the
keys: the assignment decides where people's tasks run, but where a task runs, its content lies in clear
([A7](KONZEPT.md#a-7)).
The security page says so; the assignment dialog does not yet
([KOR-41](#kor-41--organization-wide-device-assignment)).
How this reads against [idea 35](KONZEPT.md#k-idee-35)
("the assignment steers computing capacity, not data access") is [decision D1](#decisions-for-the-orchestrator).

## 7. What the hub sees

The exhaustive list is [04 §7](spec/04-crypto.md#7-what-the-hub-sees-in-plaintext-exhaustive).
For keys it means: the
hub stores public keys, the two logs, wraps and signatures, the sealed bundle slots and the agent's sealed handover;
it never holds or derives a scope key, a private key, a PRF output, a code or a credential value (enforced by the
zero-knowledge canary scan, KM-36); its own operator settings aside, the credentials it holds are its read login
at the log store of the production logs ([ADR-775](adr/775-production-logs-through-the-hub.md)) and the private key of its read-only GitHub App ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), rule [E-83](KONZEPT.md#e-83)), and for a
`loki.query` it sees the query text and relays the result in memory only.
Since ADR-1937 W1 it also stores every GitHub webhook delivery it accepted completely and in the clear, headers and body, for every repository ([E-94](KONZEPT.md#e-94)).
No key is involved: a delivery is verified with the hook's own HMAC secret, which stays in the hub's database, and stored as GitHub sent it.
The feed of the platform devices keeps its routed fields sealed for the platform key as before (04 §4.15).
A GitHub App of the hub that writes for coordination is decision D-1 of [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) (rule [E-88](KONZEPT.md#e-88)), which the owner took on 2026-12-18 for the merge ([ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7):
the hub merges with the one existing App of DFX Agent through its shared credential provider (the owner's decision of 2026-12-19): tokens per repository and operation in memory only, a key of that App made for the hub alone (KM-36), no separate merge App.
Of a workgroup's sealed settings it keeps only the merge constraints in the clear (section 3, `hub.wg_merge_constraints`), by the owner's order on ADR-1316 D-7.
It sees the metadata of rights and key distribution (who is entitled to which
epoch, who wrapped for whom, when a rotation happened) and the counters of [A4](KONZEPT.md#a-4).
The read log of
sessions is metadata too (IDs only): which session read which workgroup or task when and on whose instruction
([ADR-089](adr/089-sessions-read-like-their-human.md) §4).

An **active** hub can do more, and the model does not hide it ([04 §9](spec/04-crypto.md#9-threat-model)):
withhold data and serve an old log (detected per client, KM-08); **serve malicious JavaScript**, which receives every
key of every browser that loads it, the identity included (not solvable for web end-to-end encryption; mitigated by
CSP, SRI and the reproducible build); for accounts registered before ADR-060, have the operator certify a false
identity unless the account code is used ([ADR-060](adr/060-direct-admission-of-existing-accounts.md)); and – today –
present an invented organization to a platform device ([gap KOR-55](#kor-55--trust-anchor-of-the-runner)).

## 8. Reading across workgroups

Until KOR-45 ([ADR-024](adr/024-session-read-scope.md)) a session read with the rights of its task owner
**intersected with its own workgroup**; other workgroups were visible by name only.
The device holds exactly the keys
of its assigned workgroups (KM-14), so this is also what it *can* read.
KOR-45 lifted the intersection with the
workgroup ([ADR-089](adr/089-sessions-read-like-their-human.md): points 1, 2 and 4-6 below are built, way B of point 3
is not).
The key model requires of it:

1. **Rights:** since [ADR-636](adr/636-the-agent-acts-as-the-agent-of-its-task.md) ([E-72](KONZEPT.md#e-72)
   point 2C, which replaces "owner ∩ instructing human") a session reads its own workgroup and the organization level
   only, whoever instructs it, evaluated at call time on the verified log (the task owner must still read the
   workgroup).
   Every other workgroup is `forbidden` alike, so no writer of a task learns through the agent what only
   the owner may read.
   The points 2-4 below describe the way A/B choice for cross-workgroup reads that ADR-089 built;
   with 2C no session reads another workgroup.
2. **Keys – way A, existing entitlement (default, no change of the verifiers):** the device reads another workgroup
   with a `WK` it already holds because it is **assigned** to that workgroup (directly, or through the
   organization-wide assignment of KOR-41).
   KOR-45 may not add a wrap rule, a new scope or a wrap from a human to a
   device that the log does not entitle – its own scope boundary says the log verifiers are only used through existing
   wraps, and a wrap outside the log is refused by every verifier (KM-05, KM-06).
   A workgroup whose key the device does
   not hold is answered as unreadable with the reason and the triggered action (E-05: the admin is asked to assign the
   device, or to give it to the organization), never silently empty.
   Because the key is technically required, this is
   the exception of [E-11](KONZEPT.md#e-11), not a release the user must give in advance.
   Target of
   [ADR-538](adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](KONZEPT.md#e-62), last steps of P7): the central
   executor, which holds the workgroup keys, evaluates and answers the read and seals the answer under the session
   key; a runner device of the platform holds no `WK`, and the assignment condition stays as a rule of which device
   serves which workgroup.
3. **Keys – way B, a read release per task (only as a cryptography package):** KOR-45's text also names "a release the
   human gives when creating the task, without an extra step".
   In the key model that is a **new entitlement**: a
   signed membership-log entry by the owner (and, for an instruction of another human, by that human) "device D may
   read workgroup B for task T", visible in the log, ended by the task's end or a revocation, with B's `WK` in R at
   the end; W2, catch-up, R and the batch rule must know it in all three verifiers, with vectors.
   That is Spur-K work
   outside KOR-45's boundary; whether it is wanted is [decision D3](#decisions-for-the-orchestrator).
4. **What lies where:** content of another workgroup that a session read is plaintext in that session's VM, in what it
   writes into its own workgroup (chat, whiteboard, results) and in its context checkpoints (KOR-33), which are sealed
   under the **session's** workgroup key.
   Reading across workgroups therefore copies content into the reading
   workgroup's scope, the way a human copying a text does ([idea 30](KONZEPT.md#k-idee-30), last sentence).
   Required:
   the harness tells the session that every reader of its workgroup can see what it writes there; the security page
   says it; every such read is in the read log (point 5).
   A stricter mode – hand the session only what every current
   reader of its workgroup may read – may be offered as a voluntary workgroup setting (E-11: restrictions are
   optional), never as the default.
5. **Audit:** every read names the owner, the person whose instruction the turn follows (for the audit only) and the
   reading session ([§8 point 6](KONZEPT.md#k-8-b6)).
6. **Check:** the decision table (own workgroup, organization level, every other workgroup refused, an owner who lost
   the workgroup) and an attack test "member B instructs A's session to read a workgroup only A reads" → refused like
   any other workgroup.

## 9. Rules and their evidence

Evidence: `file.json#name` is a vector of `contracts/vectors/` (a negative vector by its `name`, a positive case by its
`name`, or a top-level entry); every implementation – the hub reference `agent_hub`, the runner copy
`agent_runner.crypto` and the web core `web/src/core` – runs every vector of the log and crypto files.
`test:` names a
test of a rule that only one component enforces, as `path::test name`.
`gap <package>` (for example `gap KOR-55` or `gap AUTH-05`) marks a rule that is not built yet.

- Rule: KM-01
  - Statement: A user identity is drawn by the browser at registration; the hub stores only public keys and bundle slots sealed under a KEK from one passkey's PRF output (32 bytes) or from the 16-byte recovery code, bound to user and slot.
  - Enforced by: web; hub stores
  - Evidence: `bundle.json#other_slot`; `bundle.json#other_user`; `kdf.json#prf_31_bytes`; `kdf.json#recovery_code_15_bytes`
- Rule: KM-02
  - Statement: Only a passkey that yields PRF is kept: a registration (or an added passkey) without PRF output is withdrawn ([E-12](KONZEPT.md#e-12)); no recovery-code step at registration ([E-13](KONZEPT.md#e-13)).
    Built state; replaced by KM-47 when AUTH-06 is built ([E-55](KONZEPT.md#e-55)).
  - Enforced by: web, hub
  - Evidence: test:`web/e2e/invite-platform.spec.ts::a passkey without PRF is refused`; test:`tests/platform/hub/auth/test_jobs.py::test_the_registered_user_withdraws_an_unfinished_registration`; test:`web/tests/ui/passkeys.test.tsx::adds a passkey on this device; another passkey answering and refusals are reported`
- Rule: KM-03
  - Statement: The identity bound to a code is proven, not asserted: registration proves the invitation code (`inv_sig`), an identity anchor is a root `user_certify` or an `id_sig` of the platform invitation of exactly that account.
  - Enforced by: hub, all verifiers
  - Evidence: `invite.json#register_other_code`; `log.json#admit_invitation_without_proof`; `log.json#admit_proof_of_other_code`; `log.json#admit_proof_for_other_account`
- Rule: KM-04
  - Statement: Every scope key is random (never derived from another) and has an epoch; it reaches a recipient as an HPKE wrap whose info binds scope, scope ID, epoch and recipient, signed by the wrapper – or, for an invitee, inside the invitation package sealed under the code's `package_key` (KM-26).
  - Enforced by: all
  - Evidence: `wrap.json#other_recipient_id`; `wrap.json#other_epoch`; `wrap.json#other_scope`; `wrap.json#signature_other_wrapper`; `invite.json#package_other_code`
- Rule: KM-05
  - Statement: A wrap is accepted only for a recipient the verified log entitles now (W2) and from the recipient itself (W1) or a holder of that epoch; the hub stores it only under its own log state (W3), recipients check again.
  - Enforced by: all
  - Evidence: `log-wraps.json#recipient_not_entitled`; `log-wraps.json#hub_forges_wrap`; `log-wraps.json#epoch_in_future`; `log-wraps.json#W2_former_holder_of_old_epoch`
- Rule: KM-06
  - Statement: Only principals of the verified log receive wraps: an ID outside it (an agent, a support person without a release, anything the hub names) is never a recipient, while the same wrapper and epoch are valid for a principal of the log.
  - Enforced by: all
  - Evidence: `log-wraps.json#principal_outside_log_is_no_recipient`; `log-wraps.json#W2_creator_for_device`
- Rule: KM-07
  - Statement: Membership is decided only by the signed, hash-chained org log, verified against the pinned founder key (L1–L8); the hub cannot inject a member, swap keys or forge an entry.
  - Enforced by: all
  - Evidence: `log.json#L4_hub_injects_member`; `log.json#accept_swapped_keys`; `log.json#L3_founder_not_pinned`; `log.json#admit_forged_by_hub`
- Rule: KM-08
  - Statement: A client stores the verified head and refuses a log that does not extend it (L9); an event beyond the head forces a refresh, a missing head is a fork (L10).
  - Enforced by: all
  - Evidence: `log.json#L9_shorter`; `log.json#L9_fork`; `log.json#L10_lh_beyond_head`
- Rule: KM-09
  - Statement: Platform devices, platform invitations, user certifications, the role `inviter` and the platform access of a **team** org exist only as root-signed platform-log entries; the hub cannot extend that log.
    (A private org's platform access comes from its genesis, which only the hub binds to an invitation: KM-31.)
  - Enforced by: all
  - Evidence: `platform-log.json#P4_hub_certifies_device`; `platform-log.json#P3_root_not_pinned`; `log.json#assign_without_platform_access`
- Rule: KM-10
  - Statement: Org key: members and devices assigned to at least one workgroup of the org; a device without a workgroup is no reader of the org key ([ADR-007](adr/007-devices-receive-org-key.md)).
  - Enforced by: all
  - Evidence: `log-wraps.json#W2_org_key_for_device_with_workgroup`; `log-wraps.json#org_key_for_device_without_workgroup`
- Rule: KM-11
  - Statement: Workgroup key: explicit members, members on the default workgroup, every active admin by inheritance (read only, all epochs, archived workgroups too), assigned devices.
  - Enforced by: all
  - Evidence: `log-wraps.json#W2_admin_by_inheritance_for_member`; `log-wraps.json#W2_for_admin_on_archived_workgroup`; `log-wraps.json#admin_catch_up`
- Rule: KM-12
  - Statement: Writing a workgroup needs explicit `write` at the author's `lh` and at receipt (the hub; the runner for a `prompt`, in its verified head); the inherited read never writes.
  - Enforced by: all
  - Evidence: `log-events.json#E5_reader_prompts`; `log-events.json#hub_E5_at_receipt`; `log-events.json#E5_archived_workgroup`; test:`tests/platform/runner/prompts/test_inbound.py::test_a_prompt_of_an_author_without_the_right_in_the_verified_head_is_kept_only_as_history`
- Rule: KM-13
  - Statement: Credential key: the owner and devices assigned to a workgroup with the owner's **explicit** access; never through an admin's inherited read.
  - Enforced by: all
  - Evidence: `log-wraps.json#cred_owner_for_device`; `log-wraps.json#cred_admin_inherited_read_not_eligible`; `log-wraps.json#cred_user_not_owner`
- Rule: KM-14
  - Statement: A device holds keys only of what it is assigned to: never the `WK` of another workgroup; a decertified platform device is no recipient.
  - Enforced by: all
  - Evidence: `log-wraps.json#recipient_not_entitled`; `log-wraps.json#recipient_decertified`; `log.json#assign_decertified_device`
- Rule: KM-15
  - Statement: An organization that admitted a user without the user's consent ([ADR-060](adr/060-direct-admission-of-existing-accounts.md)) gets none of the user's credentials: its devices are no `CK` recipients, while a consented member's `CK` reaches the same device.
  - Enforced by: all
  - Evidence: `log.json#cred_device_of_org_without_consent`; `log-wraps.json#cred_device_of_org_with_consent`
- Rule: KM-16
  - Statement: A direct admission names two identity anchors in the platform log (the subject's and the admitting admin's) and carries the wraps of the current org and default-workgroup epochs.
  - Enforced by: all
  - Evidence: `log.json#admit_hub_swaps_keys`; `log.json#admit_admitter_unproven`; `log.json#admit_batch_without_wraps`
- Rule: KM-17
  - Statement: Losing the right to read a scope rotates it in the same atomic batch (R); leaving and self-demotion leave R `pending` for the others; the hub refuses any other batch.
  - Enforced by: all
  - Evidence: `log-rotation.json#rotate_missing`; `log-rotation.json#rotate_extra`; `log-rotation.json#admin_demoted_without_rotation`; `log-rotation.json#leave_without_rotation`
- Rule: KM-18
  - Statement: New epochs are wrapped for every remaining reader in the same batch, never for the removed principal.
  - Enforced by: all
  - Evidence: `log-rotation.json#wrap_missing_for_remaining_recipient`; `log-rotation.json#wrap_for_removed_member`; `log-rotation.json#admin_demoted_wrap_for_demoted`
- Rule: KM-19
  - Statement: A new workgroup's first epoch is wrapped in the creating batch for every reader, every admin included.
  - Enforced by: all
  - Evidence: `log-rotation.json#wg_create_without_wraps`; `log-rotation.json#wg_create_without_admin_wrap`
- Rule: KM-20
  - Statement: `CK` is never in R; a device losing eligibility makes the owner's browser rotate `CK` and re-encrypt the records.
  - Enforced by: web
  - Evidence: `log-rotation.json#main_15_device_unassign`; test:`web/tests/core/jobs/credential-rewrap.test.ts::finds devices that lost eligibility and when`
- Rule: KM-21
  - Statement: A removed or excluded principal authors nothing (entries, events, new wraps); an event in the previous epoch is accepted for 600 s after a rotation only from an author that still has the right at receipt.
  - Enforced by: all
  - Evidence: `log.json#L8_removed_author`; `log-events.json#author_removed_at_lh`; `log-events.json#E5_decertified_device`; `log-wraps.json#removed_wrapper_at_hub`; `log-events.json#hub_E5_at_receipt`; `log-events.json#hub_E6_grace_over`
- Rule: KM-22
  - Statement: Every event is encrypted under a per-event key from the scope key, AAD = canonical header, signed by its author over header and raw ciphertext; kinds are bound to scope and author kind.
  - Enforced by: all
  - Evidence: `event.json#header_changed_after_signing`; `event.json#other_author_key`; `log-events.json#E3_prompt_by_device`; `log-events.json#E3_hook_by_user`
- Rule: KM-23
  - Statement: A platform session has no key: what it produces is sealed and signed by the device that runs it, only for a session on that device.
  - Enforced by: all; runner
  - Evidence: `log-events.json#hub_E7_session_on_other_device`; `log-events.json#E7_reader_other_session_device`; `log-events.json#E5_device_not_assigned`
- Rule: KM-24
  - Statement: Credential records are sealed under `k_cred` from the owner's `CK` and signed by the owner or an eligible device acting on the owner's request; device requests are sealed to one device and signed by the user.
  - Enforced by: all
  - Evidence: `credential.json#other_ck`; `credential.json#version_bumped`; `request.json#signed_by_device`; `request.json#other_device_key`
- Rule: KM-25
  - Statement: The runner keeps scope keys and outbox content only under its storage key, derived from the device identity.
  - Enforced by: runner
  - Evidence: `kdf.json#storage_key`; test:`tests/platform/runner/crypto/test_storage.py::test_storage_key_matches_the_shared_vector`
- Rule: KM-26
  - Statement: Invitation code: one use, expiry, revocation; the sealed package opens only with the code and carries `OK` and the keys of the invited and default workgroups.
  - Enforced by: all
  - Evidence: `invite.json#package_other_code`; `log.json#L7_accept_twice`; `log.json#invite_revoked`; `log.json#invite_of_removed_admin`; `log.json#invite_of_demoted_admin`; `log.json#invite_expired`; `log.json#L5_invite_default_wg`
- Rule: KM-27
  - Statement: Org and platform device identities are bound to their invitation by `enroll_sig` and `inv_sig` over the enrollment text.
  - Enforced by: all
  - Evidence: `enroll.json#other_invite_key`; `enroll.json#enroll_sig_missing`; `platform-log.json#certify_swapped_key`
- Rule: KM-28
  - Statement: The agent of a person never receives the person's identity: it holds its own key pair and receives the user's public keys and its delegation certificate sealed to its key **and** bound to a handover secret the hub never sees; its label is sealed to the user ([ADR-082](adr/082-agent-own-identity.md)).
  - Enforced by: all (agent tool, hub, web)
  - Evidence: `agent.json#user_anchor_other_agent`; `agent.json#cert_other_user`; `agent.json#cert_other_gen`; `agent.json#label_to_agent_key`
- Rule: KM-29
  - Statement: Any number of active orchestrators per user ([ADR-432](adr/432-any-number-of-orchestrators.md)); every new pairing needs a passkey gesture and replaces none; revocation refuses that agent's key at once and deletes its sealed identity, the user's other agents stay.
    (With AUTH-07 the gesture becomes the fresh proof of any sign-in method of the account, KM-50.)
    That an agent with full access cannot approve a pairing with its own signature is the built state and a defect to be opened ([ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) A1).
  - Enforced by: hub
  - Evidence: test:`tests/platform/hub/agents/test_pairing.py::test_a_new_confirmation_leaves_the_other_orchestrators`; test:`tests/platform/hub/agents/test_pairing.py::test_concurrent_confirmations_of_one_user_leave_both_orchestrators`; test:`tests/platform/hub/agents/test_revoke.py::test_the_session_revokes_one_agent_at_once`
- Rule: KM-30
  - Statement: Revoking or replacing the agent rotates it out: its removal (or its replacement by a higher generation) puts every scope it read into R of the same batch, a removed, replaced or superseded agent is no recipient of any scope or of `CK`, and the user's client rotates `CK` afterwards.
    An agent that held the user's identity before its conversion keeps that copy (no rekey, [ADR-082](adr/082-agent-own-identity.md) §5).
  - Enforced by: all
  - Evidence: `log-rotation.json#agent_removed_by_user_without_rotation`; `log-rotation.json#agent_replaced_by_higher_gen`; `log-wraps.json#wrap_to_removed_agent`; `log-wraps.json#wrap_to_replaced_agent`; `log-wraps.json#cred_superseded_agent_is_no_reader`
- Rule: KM-31
  - Statement: A platform device trusts an org (founder, platform access) only on evidence it verifies itself against the root key.
  - Enforced by: runner
  - Evidence: gap KOR-55
- Rule: KM-32
  - Statement: Write access to the default workgroup can be reduced to read by an admin (R stays empty: the member still reads; E5 refuses its writes); new members still start with write.
  - Enforced by: –
  - Evidence: gap KOR-55
- Rule: KM-33
  - Statement: A support person reads or writes a workgroup only through an explicit, revocable release of that workgroup to support in the log plus a valid root-signed support role bound to its root certification; the release is given only by an admin or a writer, support never receives `OK` or `CK`, writes only prompts and the workgroup whiteboard under a `write` release, and revocation rotates.
  - Enforced by: all
  - Evidence: `log.json#support_grant_by_reader`; `log.json#support_grant_forged_by_hub`; `platform-log.json#support_role_without_certification`; `log-wraps.json#support_wrap_without_release`; `log-wraps.json#support_wrap_org_scope`; `log-wraps.json#support_wrap_unknown_to_reader`; `log-wraps.json#support_wrap_after_role_end`; `log-wraps.json#support_person_reads_released_workgroup`;
    `log-rotation.json#support_revoke_without_rotation`; `log-rotation.json#support_revoke_new_epoch_wrapped_to_support`; `log-events.json#support_event_read_release`; `log-events.json#support_writes_support_info`; `log-events.json#support_event_hub_after_role_end`; test:`tests/platform/hub/support/test_support.py::test_revocation_rotates_and_shuts_the_person_out`
- Rule: KM-34
  - Statement: A session reads only its own workgroup and the organization level, whoever instructs it ([E-72](KONZEPT.md#e-72) point 2C, [§8](#8-reading-across-workgroups)); the person of the turn is named in the audit only.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](KONZEPT.md#e-62), last steps of P7): the central executor evaluates and answers the read with the keys it holds; the assignment of the session's device stays the condition.
  - Enforced by: runner
  - Evidence: test:`tests/platform/runner/queries/test_cross_workgroup.py::test_the_decision_table`; test:`tests/platform/runner/queries/test_cross_workgroup.py::test_a_session_reads_only_its_own_workgroup_whoever_instructs_it`; test:`tests/platform/runner/queries/test_cross_workgroup.py::test_the_person_captured_when_the_read_arrived_is_named_in_the_audit`
- Rule: KM-35
  - Statement: Credentials owned by an organization (a company identity, an organization's subscription, its KAS login) are readable by the devices that run its tasks and by its admins, never by every member ([ADR-078](adr/078-github-identities.md), [ADR-1892](adr/1892-subscriptions-owned-by-an-organization.md)).
    Amended 2026-12-23 (owner, [ADR-418](adr/418-subscription-mailboxes-from-kas.md) as amended): the organization's one `kas` record is sealed under the same scope; its readers are the active admins and their agents, and no device opens it (the hub serves it to no device).
    The organization's `cred` scope has its assigned member devices, its active admins and their agents that are not revoked as readers.
    Amended 2026-12-21 (owner, ADR-1892 section 6 "Amended 2026-12-21"): among the devices only the central executors (named by a valid central certificate, ADR-538 section 1) are readers; no runner device - platform device or device of an organization - holds the key from the next rotation on.
    A member that is no admin and a removed or demoted admin are no readers.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62), P6): among platform devices only the central executors are readers; devices of an organization stay readers until D-538-1.
    Superseded on 2026-12-21 for the organization's `cred` scope by the amendment above: there devices of an organization are no readers either, and the target holds from the code of that amendment on, not only from P6.
  - Enforced by: all
  - Evidence: `log-wraps.json#cred_org_admin_for_device`; `log-wraps.json#cred_org_device_for_device`; `log-wraps.json#cred_org_admin_self`; `log-wraps.json#cred_org_device_for_admin`; `log-wraps.json#cred_org_admin_for_other_admin`;
    `log-wraps.json#cred_org_member_is_no_recipient`; `log-wraps.json#cred_org_removed_admin_is_no_recipient`; `log-wraps.json#cred_org_member_is_no_wrapper`; `log-wraps.json#cred_org_removed_admin_is_no_wrapper`
- Rule: KM-36
  - Statement: The hub never holds a scope key, private key, PRF output, code or credential value (its own operator settings aside: the database credentials, ADR-775 its read login at the log store and ADR-1137 the private key of its read-only GitHub App); a full flow leaves no canary in its database or logs.
    The exception of [ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (rule [E-83](KONZEPT.md#e-83)): the App's key lies in the hub's service environment, its installation tokens in the hub's memory only.
    One further exception, decision D-1 of [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) (rule [E-88](KONZEPT.md#e-88)) as the owner settled it on 2026-12-19: the hub writes with the one existing App of DFX Agent (6080269) through its shared credential provider ([ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7).
    The key that provider uses is made for the hub alone and reaches it only through the per-device age/YubiKey process; its tokens, per repository and operation, live in the hub's memory only; no separate merge App and no other writing App.
  - Enforced by: hub
  - Evidence: test:`e2e/platform/specs/e2e-09-zero-knowledge.spec.ts::the hub sees no confidential content over the full flows`; test:`tests/platform/hub/requests/test_devices_and_zero_knowledge.py::test_canaries_never_reach_hub_storage`
- Rule: KM-37
  - Statement: VMs hold no scope key and no platform credential at rest: no session account can reach the guest agent's cryptography library in `/opt/agent-guest/crypto` or the boot key, which lives only in the memory of the guest's control process, the guest holds no key but its boot key (the second exception below), and a work VM holds none of the platform's credentials.
    Two stated exceptions.
    First (KM-41, [ADR-082](adr/082-agent-own-identity.md) §9.7): the system account `agent-orch` of a session VM holds the main orchestrator's agent tool with its cryptography library in `/opt/agent-orch` (`0750` of root and that account):
    the packages `agent_platform`, `agent_runner` and `agent_guest` (the tool imports the runner's `crypto`, `encoding`, `errors`, `install`, `login`, `sessions` (`clip`, for the text log of local sessions) and `sync` modules and the guest's `tmux`, `transcript` and `scanner`;
    the rest of both packages is shipped there unused), `agent_cli.keys` and the wheels pinned in `images/versions.json` (`cryptography`, `cffi`, `httpx` and their dependencies;
    not the Telegram client library: the sign-in that `vault telegram` starts as a program of its own, `agent_platform.telegramlogin` of ADR-904 S2b, runs only on the owner's computer) and, while that session is the orchestrator, the agent's own key (`/var/lib/agent-orch`, `0700`);
    the session (Claude Code) can neither read the key nor start the tool.
    Second ([ADR-538](adr/538-a-runner-is-only-hardware.md) §3, rule [E-62](KONZEPT.md#e-62), built with step P3; [04-crypto.md](spec/04-crypto.md) §4.15b):
    the guest's control process draws an X25519 **boot key** at each of its starts and holds the private key in its memory only - never in a file, the journal, a log or a socket -, names the public key in its session start answer and opens items sealed to it;
    with the guest change `ADR-538-P4-transfer` (ADR-538 §4b, [04-crypto.md](spec/04-crypto.md) §4.15f and §4.15g) the same process also seals an operation's items and archives to the central executor the hub named, under data keys it draws for one item or transfer each and keeps in its memory only;
    for that it loads the pinned `cryptography` wheel (with `cffi` and `pycparser`, the pins of `images/versions.json` the first exception uses) from `/opt/agent-guest/crypto`, which belongs to root - the account of the control process;
    the guest agent has no other account besides `platform` of its API process - with no access for group or others, so neither `platform`, `agent-orch` nor a session account can import or read it, and the control process takes the library from that directory or does not start.
    The system's own `python3-cryptography` package of the base image (`/usr/lib/python3/dist-packages`, a dependency of cloud-init on Ubuntu 24.04) may exist and be readable by session accounts; it is not the guest agent's library and holds no key: the control process refuses every copy but the file in `/opt/agent-guest/crypto` (`bootkey._library`, the `samefile` check).
    The guest package stays stdlib-only except for the one module `agent_guest/bootkey.py`, which imports the library inside its functions and which only the control process imports.
    The boot key is no scope key and no credential: until something is sealed to it (the session grant of the central model relay, ADR-538 §3) it opens nothing.
    Target of ADR-538 §4a: from P7 the guest also holds the session keys of its own sessions, in memory and for the current boot only.
  - Enforced by: runner, guest
  - Evidence: test:`tests/platform/test_import_boundaries.py::test_guest_and_doubles_use_the_standard_library_only`; test:`tests/platform/test_import_boundaries.py::test_the_guests_cryptography_is_imported_only_when_a_boot_key_is_made`; test:`tests/platform/guest/test_bootkey.py::test_the_private_key_has_no_accessor_and_no_text`;
    test:`tests/platform/guest/sessions/test_bootkey_answer.py::test_the_boot_key_is_written_nowhere`; test:`tests/platform/images/test_provisioning.py::test_the_guest_agents_cryptography_is_the_pinned_wheel_for_the_control_process_alone`; test:`tests/platform/images/test_workvm_attack_probes.py::test_credential_search_reports_counts_and_paths_never_the_secret`;
    test:`tests/platform/images/test_provisioning.py::test_the_agent_tool_wheels_cover_its_third_party_imports`; test:`tests/platform/guest_linux/test_orchestrator_linux.py::test_a_session_user_cannot_read_the_key_or_reach_the_relay`
- Rule: KM-38
  - Statement: A remembered browser keeps the identity only under a non-extractable key of that browser profile; "Forget" deletes it there.
  - Enforced by: web
  - Evidence: test:`web/tests/core/persist/device-key.test.ts::stores the key itself non-extractable`; test:`web/tests/core/persist/device-key.test.ts::remembers, survives a reload, unlocks the same identity and forgets`
- Rule: KM-39
  - Statement: The agent is a sub-principal of its user in every membership log: added only with a delegation certificate signed by the user's identity (by the user or by the certified agent itself), any number of active agents per user:
    an agent added `alongside` ([ADR-432](adr/432-any-number-of-orchestrators.md)) takes a generation no other agent of the user has and above every agent added without it, an agent added without it has a strictly higher generation than any earlier one and replaces the user's active agents, never re-added after a removal other than together with its user;
    an agent cannot add another agent and a hub cannot insert one.
    The first half is a defect to be opened for an agent with full access ([ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) A1); the second stays.
  - Enforced by: all
  - Evidence: `log.json#agent_add_cert_by_other_key`; `log.json#agent_add_cert_for_other_pub`; `log.json#agent_adds_another_agent`; `log.json#agent_add_second_agent_same_gen`; `log.json#agent_add_lower_gen`; `log.json#agent_add_removed_agent_again`; `log.json#alongside_generation_taken`; `log.json#alongside_older_than_replacing_agent`; `log.json#alongside_revoked_agent_again`;
    `log.json#alongside_false`
- Rule: KM-40
  - Statement: The active agent receives exactly what its user receives and authors with exactly its user's rights: every scope and epoch (also older ones and inherited reads), the user's `CK`, nothing its user cannot read.
  - Enforced by: all
  - Evidence: `log-wraps.json#W2_user_for_its_agent`; `log-wraps.json#W2_older_epoch_for_agent`; `log-wraps.json#agent_receives_no_scope_its_user_cannot_read`; `log-wraps.json#cred_owner_for_its_agent`; `log-events.json#prompt_by_agent_of_writer`; `log.json#agent_of_member_invites`
- Rule: KM-41
  - Statement: The orchestrator on platform hardware draws its key in the session VM under an account of its own, only in the user's private organization on a platform device, receives the handover signed by the user and ends with the session.
  - Enforced by: runner, guest
  - Evidence: test:`tests/platform/runner/orchestrator/test_work.py::test_keys_only_for_a_running_main_session_of_a_private_org_on_a_platform_device`; test:`tests/platform/runner/orchestrator/test_work.py::test_a_handover_not_signed_by_the_task_owner_is_refused`; test:`tests/platform/runner/orchestrator/test_relay.py::test_a_relay_of_any_other_session_is_refused_and_never_reaches_the_hub`;
    test:`tests/platform/guest/orchestrator/test_orchestrator.py::test_keys_only_for_an_active_running_main_session`; test:`tests/platform/guest/orchestrator/test_routes.py::test_only_the_claimed_orchestrator_reaches_the_tool`; test:`tests/platform/guest/orchestrator/test_orchestrator.py::test_the_orchestrator_ends_with_a_stopped_or_failed_session_only`;
    test:`tests/platform/guest_linux/test_orchestrator_linux.py::test_a_session_user_cannot_read_the_key_or_reach_the_relay`; test:`tests/platform/runner/contexts/test_orchestrator_session.py::test_an_orchestrator_session_is_never_checkpointed`
- Rule: KM-42
  - Statement: The platform key (ADR-470): every certified platform device - never a device of an organization - receives the platform key, certified by the root and confirmed against the certificate, and through it every user's `CK`;
    a `CK` is accepted only from a certified platform device (its key from the verified platform log), and new secrets are sealed only for an epoch with no later decertification.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62), open deviation in [part D](KONZEPT.md#d-offen)): from step P5 new secrets go to a central platform key held only by central executors, and runner devices hold no platform key after the strip (P6); this row describes the state built today.
  - Enforced by: hub, runner
  - Evidence: test:`tests/platform/hub/platformkey/test_platformkey.py::test_the_operator_is_refused`; test:`tests/platform/hub/platformkey/test_platformkey.py::test_a_device_is_refused`; test:`tests/platform/runner/platformkey/test_platformkey.py::test_a_platform_device_takes_the_key_and_the_credential_keys`;
    test:`tests/platform/runner/platformkey/test_platformkey.py::test_refused_wraps_are_never_stored`; test:`tests/platform/runner/platformkey/test_platformkey.py::test_pages_refusals_and_the_usable_rule`; test:`tests/platform/hub/crypto/test_platformkey.py::test_a_device_opens_only_the_certified_key`
- Rule: KM-43
  - Statement: One identity per account, one slot per sign-in method ([ADR-563](adr/563-one-account-model.md) §2): `passkey:` (PRF), `passphrase:` (passkey without PRF), `password`, `key:` and the optional `recovery`, each bound to user and slot (AAD, HPKE info); no method creates a second identity, nothing is re-encrypted.
  - Enforced by: all
  - Evidence: `opaque.json#password_slot_other_user`; `opaque.json#password_slot_as_passphrase_slot`; `access-key.json#slot_other_user`; `access-key.json#slot_other_key_id`; `method.json#method_other_slot`
- Rule: KM-44
  - Statement: A method or slot is added or replaced only with `method_sig` of the identity over kind, method, the hash of the method's public material, slot and the hash of the slot ciphertext, plus a fresh proof of a method of the account;
    the hub verifies it, so no server path grants decryption ([04 §4.18](spec/04-crypto.md#418-method-add-signature-and-proof-new-adr-563-7-built-by-auth-02-and-auth-03)); required on the new methods' paths from AUTH-03 and on the legacy passkey and recovery writes from AUTH-07.
  - Enforced by: hub, all clients
  - Evidence: gap AUTH-03
- Rule: KM-45
  - Statement: Password and passphrase use OPAQUE: the hub holds the record, never the secret, the export key or a KEK; without the server setup, which is never in the database or a backup, a copy of either allows no offline guess; an unknown handle gets a fake answer; with the setup each guess costs one Argon2id run (64 MiB, 3 passes, 4 lanes).
  - Enforced by: hub, web, agent tool
  - Evidence: `opaque.json#login_unknown_identity_fake_answer`; gap AUTH-05
- Rule: KM-46
  - Statement: An access key opens its slot `key:<key_id>` with its X25519 half (HPKE) and signs in with its Ed25519 half; the key file holds both seeds and nothing of the hub.
  - Enforced by: web, agent tool, hub
  - Evidence: gap AUTH-04
- Rule: KM-47
  - Statement: A passkey without PRF opens the identity only through its passphrase slot (or a remembered browser, KM-38); a passphrase slot of an existing account is written only from an unlocked identity (KM-44).
  - Enforced by: web
  - Evidence: gap AUTH-06
- Rule: KM-48
  - Statement: An email handle opens nothing: verifying or changing it never yields a slot, a key or a session without the password; there is no reset path (route inventory test).
  - Enforced by: hub
  - Evidence: gap AUTH-05
- Rule: KM-49
  - Statement: A password or passphrase is accepted only at ≥ 2^60 estimated guesses or as ≥ 5 generated words of a 7776-word list, with the same vectors in the web client and the agent tool.
  - Enforced by: web, agent tool
  - Evidence: gap AUTH-05
- Rule: KM-50
  - Statement: No rule depends on an account type: an access key is a sign-in method of the account, a delegated agent key never holds or opens the identity (KM-28), and confirming a delegated agent needs a fresh proof of a sign-in method of the account, never the agent key alone.
  - Enforced by: hub, web, agent tool
  - Evidence: gap AUTH-07

## 10. Concordance with the concept

Every section and idea of [part A](KONZEPT.md#teil-a--das-konzept), every rule of part B and every interpretation of
part C, with its bearing on the key model.
Status: **carried** (the key model supports it as built), **carried
(pending KOR-NN)** (designed in a package not yet on `develop`), **gap → KOR-NN** (the named package must close it, §11),
**decision needed** (a tension this comparison cannot resolve, [§11](#decisions-for-the-orchestrator)), **none** (no
bearing on keys).

- Concept: [Grundprinzip](KONZEPT.md#k-gp)
  - Bearing on the key model: Encrypted platform; hierarchy organization → workgroup → task gives the scopes; no task key.
  - Status: carried
  - Section: [§3](#3-scopes)
- Concept: [§1](KONZEPT.md#k-1)
  - Bearing on the key model: Users and devices only by invitation code.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when), KM-26
- Concept: [§1 point 4](KONZEPT.md#k-1-b4)
  - Bearing on the key model: Devices authenticate with a device key "similar to SSH".
  - Status: carried
  - Section: KM-27
- Concept: [§2](KONZEPT.md#k-2)
  - Bearing on the key model: Private org at the first login: genesis gives the founder `OK_1`, `WK_1`.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when)
- Concept: [§3](KONZEPT.md#k-3)
  - Bearing on the key model: Several VMs and devices per workgroup: every device of the workgroup is a `WK` reader.
  - Status: carried
  - Section: [§6](#6-where-plaintext-lies), KM-14
- Concept: [§3 point 3](KONZEPT.md#k-3-b3)
  - Bearing on the key model: DFX devices by default, own hardware optional: both are devices of §1.
  - Status: carried
  - Section: [§1](#1-principals)
- Concept: [§4](KONZEPT.md#k-4)
  - Bearing on the key model: Own Claude or API credentials under `CK`; DFX access is the operator's token on platform devices.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): the operator's credentials are records used by the central executor only, behind the central model relay (P3).
  - Status: carried
  - Section: [§2](#2-keys-per-principal), KM-24
- Concept: [§5](KONZEPT.md#k-5)
  - Bearing on the key model: Encryption and trust boundaries: the whole document; points 1–5 in the rows below.
  - Status: carried
  - Section: this document
- Concept: [§5 point 1](KONZEPT.md#k-5-b1)
  - Bearing on the key model: Client-side encryption of prompts, answers, whiteboards, credentials.
  - Status: carried
  - Section: KM-22, KM-24
- Concept: [§5 point 2](KONZEPT.md#k-5-b2)
  - Bearing on the key model: The hub sees no confidential plaintext (an active hub serving malicious JavaScript remains a residual risk), except the query text and the relayed result of a `loki.query` ([ADR-775](adr/775-production-logs-through-the-hub.md)) and the pull requests of the core repositories ([E-83](KONZEPT.md#e-83)).
    It also keeps the repository, number and state of a named linked pull request of any repository its installation reaches, and the names of the repositories the installation reaches ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) D-2).
    Since ADR-1937 W1 it also keeps every GitHub webhook delivery it accepted, whole and in the clear for every repository ([E-94](KONZEPT.md#e-94)).
  - Status: carried
  - Section: [§7](#7-what-the-hub-sees), KM-36
- Concept: [§5 point 3](KONZEPT.md#k-5-b3)
  - Bearing on the key model: Decryption only by authorised users and devices; a hub-invented org on a platform device remains.
  - Status: gap → KOR-55
  - Section: KM-05, KM-31
- Concept: [§5 point 4](KONZEPT.md#k-5-b4)
  - Bearing on the key model: The chosen execution device sees plaintext.
  - Status: carried
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [§5 point 5](KONZEPT.md#k-5-b5)
  - Bearing on the key model: Derivation, release and device distribution defined.
  - Status: carried
  - Section: this document
- Concept: [§6](KONZEPT.md#k-6)
  - Bearing on the key model: Events encrypted locally, synced encrypted; counters in clear ([A4](KONZEPT.md#a-4)).
  - Status: carried
  - Section: KM-22, [§7](#7-what-the-hub-sees)
- Concept: [§7](KONZEPT.md#k-7)
  - Bearing on the key model: Monitoring: metrics are metadata, no keys.
  - Status: none
  - Section: –
- Concept: [§8](KONZEPT.md#k-8)
  - Bearing on the key model: Persons at org and workgroup level: `accept`/`admit` and `grant` entitle.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when)
- Concept: [§8 point 1](KONZEPT.md#k-8-b1)
  - Bearing on the key model: Adding persons at both levels entitles them to the scopes.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when)
- Concept: [§8 point 2](KONZEPT.md#k-8-b2)
  - Bearing on the key model: Member = read (org scope), admin = write.
  - Status: carried
  - Section: [§3](#3-scopes)
- Concept: [§8 point 3](KONZEPT.md#k-8-b3)
  - Bearing on the key model: Default workgroup write "by default": today not reducible.
  - Status: gap → KOR-55
  - Section: KM-32
- Concept: [§8 point 4](KONZEPT.md#k-8-b4)
  - Bearing on the key model: Rights enforced in the backend and by every reader.
  - Status: carried
  - Section: KM-07, KM-12
- Concept: [§8 point 5](KONZEPT.md#k-8-b5)
  - Bearing on the key model: Sessions read within their rights, no blanket view of other workgroups.
  - Status: carried
  - Section: [§8](#8-reading-across-workgroups), KM-34
- Concept: [§8 point 6](KONZEPT.md#k-8-b6)
  - Bearing on the key model: Reads logged; reads of plaintext happen on the device and are logged there.
  - Status: carried
  - Section: [§8](#8-reading-across-workgroups)
- Concept: [§9](KONZEPT.md#k-9)
  - Bearing on the key model: GitHub token under `CK`, used only on the device.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): used only by the central executor from P4; on no runner device of the platform from P6.
  - Status: carried
  - Section: KM-13, KM-24
- Concept: [§10](KONZEPT.md#k-10)
  - Bearing on the key model: Sessions execute nothing and hold no keys.
  - Status: carried
  - Section: KM-23, KM-37
- Concept: [§11](KONZEPT.md#k-11)
  - Bearing on the key model: Operation parameters encrypted, dedupe tags from `dk_e`.
  - Status: carried
  - Section: [§3](#3-scopes)
- Concept: [§12](KONZEPT.md#k-12)
  - Bearing on the key model: Whiteboards per level: org whiteboard under `OK`, workgroup and task whiteboards under `WK`; pings are content-free.
  - Status: carried
  - Section: [§3](#3-scopes)
- Concept: [§13](KONZEPT.md#k-13)
  - Bearing on the key model: Other open decisions: no key bearing.
  - Status: none
  - Section: –
- Concept: [§13 point 1](KONZEPT.md#k-13-1)
  - Bearing on the key model: Passkey-based key management and distribution of decryption rights.
  - Status: carried
  - Section: this document
- Concept: [§14](KONZEPT.md#k-14)
  - Bearing on the key model: Repositories.
  - Status: none
  - Section: –
- Concept: [§15](KONZEPT.md#k-15)
  - Bearing on the key model: The extensions 26–47: one row per idea below.
  - Status: none
  - Section: –
- Concept: [§16](KONZEPT.md#k-16)
  - Bearing on the key model: Other final decisions.
  - Status: none
  - Section: –
- Concept: [§16 point 7](KONZEPT.md#k-16-b7)
  - Bearing on the key model: "Synchronisation and key model" still to be checked: this document; cross-device resume needs the `WK` on the second device.
  - Status: gap → KOR-58
  - Section: [§11](#kor-58--resume-after-a-device-failure)
- Concept: [Idea 26](KONZEPT.md#k-idee-26)
  - Bearing on the key model: Subagents are platform sessions: no keys, rights of the parent ([A1](KONZEPT.md#a-1)).
  - Status: carried
  - Section: [§1](#1-principals)
- Concept: [Idea 27](KONZEPT.md#k-idee-27)
  - Bearing on the key model: Test VMs hold no keys; results stored as workgroup content.
  - Status: carried
  - Section: KM-37
- Concept: [Idea 28](KONZEPT.md#k-idee-28)
  - Bearing on the key model: Browser VMs hold no keys.
  - Status: carried
  - Section: KM-37
- Concept: [Idea 29](KONZEPT.md#k-idee-29)
  - Bearing on the key model: Support release with cryptographic rights and revocation.
  - Status: carried
  - Section: KM-33
- Concept: [Idea 30](KONZEPT.md#k-idee-30)
  - Bearing on the key model: Encryption by default, passkey the only visible release, admins read every workgroup, inheritance and distribution described; revocation of the agent and of support built; read plaintext stays.
  - Status: carried
  - Section: KM-11, KM-30, KM-33, [§5](#5-revocation-and-rotation-case-by-case)
- Concept: [Idea 31](KONZEPT.md#k-idee-31)
  - Bearing on the key model: Humans, main agents and subagents distinguishable: humans and devices are principals with keys, main agents and subagents are platform sessions without keys; names and GitHub mapping are not keys (KOR-52, KOR-47).
  - Status: carried
  - Section: [§1](#1-principals)
- Concept: [Idea 32](KONZEPT.md#k-idee-32)
  - Bearing on the key model: Autonomous-first: catch-up needs no human online.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when)
- Concept: [Idea 33](KONZEPT.md#k-idee-33)
  - Bearing on the key model: Analysis session reads authorised logs: a platform session, same rules.
  - Status: carried
  - Section: KM-23
- Concept: [Idea 34](KONZEPT.md#k-idee-34)
  - Bearing on the key model: Delegated orchestrators (any number since [E-63](KONZEPT.md#e-63)) with own identity, passkey approval, audit, revocation; local or on DFX hardware.
  - Status: carried
  - Section: KM-28, KM-29, KM-30, KM-39, KM-41
- Concept: [Idea 35](KONZEPT.md#k-idee-35)
  - Bearing on the key model: Own hardware for a workgroup or the whole org: the device necessarily holds the keys of what it serves, which is data access of the device (not of people).
  - Status: decision needed
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [Idea 36](KONZEPT.md#k-idee-36)
  - Bearing on the key model: Every writer can continue a session: writers hold `WK`, their prompts are signed by themselves.
  - Status: carried
  - Section: KM-12, KM-22
- Concept: [Idea 37](KONZEPT.md#k-idee-37)
  - Bearing on the key model: GitHub identities of the org: company credentials live in the organization's `cred` scope, readable by its devices only (KOR-47).
  - Status: carried
  - Section: KM-35
- Concept: [Idea 38](KONZEPT.md#k-idee-38)
  - Bearing on the key model: Device choice: only devices assigned to the workgroup hold its key.
  - Status: carried
  - Section: KM-14
- Concept: [Idea 39](KONZEPT.md#k-idee-39)
  - Bearing on the key model: Cleanup: keys stay on the device; the VM held none.
  - Status: carried
  - Section: KM-37
- Concept: [Idea 40](KONZEPT.md#k-idee-40)
  - Bearing on the key model: Resume on another VM: context checkpoints under a key from `WK`.
  - Status: carried (pending KOR-33)
  - Section: [§3](#3-scopes)
- Concept: [Idea 41](KONZEPT.md#k-idee-41)
  - Bearing on the key model: PR conflict fix by resume; PR → task tag from `WK`.
  - Status: carried (pending KOR-33)
  - Section: [§3](#3-scopes)
- Concept: [Idea 42](KONZEPT.md#k-idee-42)
  - Bearing on the key model: Roles restrict operations, not keys.
  - Status: none
  - Section: –
- Concept: [Idea 43](KONZEPT.md#k-idee-43)
  - Bearing on the key model: Fresh context per task; "authorised platform data can still be retrieved" across workgroups.
  - Status: carried
  - Section: [§8](#8-reading-across-workgroups), KM-34
- Concept: [Idea 44](KONZEPT.md#k-idee-44)
  - Bearing on the key model: Resume after device failure needs a second device that holds the workgroup's key.
  - Status: gap → KOR-58
  - Section: [§11](#kor-58--resume-after-a-device-failure)
- Concept: [Idea 45](KONZEPT.md#k-idee-45)
  - Bearing on the key model: Free with own resources.
  - Status: none
  - Section: –
- Concept: [Idea 46](KONZEPT.md#k-idee-46)
  - Bearing on the key model: Usage counters in clear ([A4](KONZEPT.md#a-4)).
  - Status: none
  - Section: –
- Concept: [Idea 47](KONZEPT.md#k-idee-47)
  - Bearing on the key model: Prepaid credit.
  - Status: none
  - Section: –
- Concept: [E-01](KONZEPT.md#e-01)
  - Bearing on the key model: The full concept is the basis of this concordance.
  - Status: carried
  - Section: this section
- Concept: [E-02](KONZEPT.md#e-02)
  - Bearing on the key model: No upper limit: catch-up and wraps scale with principals, no fixed count.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when)
- Concept: [E-03](KONZEPT.md#e-03)
  - Bearing on the key model: The user creates only a passkey; the agent sets up everything with its own identity and its user's rights.
  - Status: carried
  - Section: KM-28, KM-40
- Concept: [E-04](KONZEPT.md#e-04)
  - Bearing on the key model: The agent can do everything the user can: as a sub-principal it receives and authors exactly what its user does.
  - Status: carried
  - Section: KM-39, KM-40, [§6](#6-where-plaintext-lies)
- Concept: [E-05](KONZEPT.md#e-05)
  - Bearing on the key model: A missing key is shown as "being unlocked" and delivered by catch-up; a key the device cannot get triggers the assignment.
  - Status: carried
  - Section: [§4](#4-who-receives-which-scope-when), [§8](#8-reading-across-workgroups)
- Concept: [E-06](KONZEPT.md#e-06)
  - Bearing on the key model: Operator GitHub account: a company account of the operator's organization in its device-only `cred` scope (KOR-47, ADR-078 §7); copies for listed users outside it stay in their `CK`.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): the token file of the runner devices is replaced by that record, used by the central executor only (P4, P6).
  - Status: carried
  - Section: [§2](#2-keys-per-principal)
- Concept: [E-07](KONZEPT.md#e-07)
  - Bearing on the key model: The operator's subscriptions are records of the operator's account under its `CK`, with `use: pool`.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): used by the central executor only, behind the central model relay; a token file on a runner device is none since 2026-12-27.
  - Status: carried
  - Section: [§2](#2-keys-per-principal)
- Concept: [E-08](KONZEPT.md#e-08)
  - Bearing on the key model: Work VM without credentials and keys.
  - Status: carried
  - Section: KM-37
- Concept: [E-09](KONZEPT.md#e-09)
  - Bearing on the key model: Nothing monitored in the work VM; it holds no platform key.
  - Status: carried
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [E-10](KONZEPT.md#e-10)
  - Bearing on the key model: Egress of work VMs.
  - Status: none
  - Section: –
- Concept: [E-11](KONZEPT.md#e-11)
  - Bearing on the key model: No release as precondition: key distribution needs no confirmation (catch-up); a key a device cannot hold is technically required, so its absence triggers the step (E-05).
  - Status: carried
  - Section: [§8](#8-reading-across-workgroups)
- Concept: [E-12](KONZEPT.md#e-12)
  - Bearing on the key model: Only PRF passkeys (replaced by E-55: a passkey without PRF keeps a passphrase slot, KM-47; built state until AUTH-06).
  - Status: carried
  - Section: KM-02
- Concept: [E-13](KONZEPT.md#e-13)
  - Bearing on the key model: No recovery-code step; the unset recovery slot.
  - Status: carried
  - Section: KM-02
- Concept: [E-14](KONZEPT.md#e-14)
  - Bearing on the key model: Credit set by the operator.
  - Status: none
  - Section: –
- Concept: [E-15](KONZEPT.md#e-15)
  - Bearing on the key model: Prices.
  - Status: none
  - Section: –
- Concept: [E-16](KONZEPT.md#e-16)
  - Bearing on the key model: USD.
  - Status: none
  - Section: –
- Concept: [E-17](KONZEPT.md#e-17)
  - Bearing on the key model: CHF equivalent.
  - Status: none
  - Section: –
- Concept: [E-18](KONZEPT.md#e-18)
  - Bearing on the key model: Direct admission with identity anchors, no credential sharing without consent.
  - Status: carried
  - Section: KM-15, KM-16
- Concept: [E-19](KONZEPT.md#e-19)
  - Bearing on the key model: Every rule here names its check; new vectors close found gaps.
  - Status: carried
  - Section: [§9](#9-rules-and-their-evidence)
- Concept: [E-20](KONZEPT.md#e-20)
  - Bearing on the key model: Community key for all users.
  - Status: carried (pending KOR-26)
  - Section: [§3](#3-scopes)
- Concept: [E-21](KONZEPT.md#e-21)
  - Bearing on the key model: Task overview.
  - Status: none
  - Section: –
- Concept: [E-22](KONZEPT.md#e-22)
  - Bearing on the key model: One repository: one set of vectors for three verifiers.
  - Status: carried
  - Section: [§9](#9-rules-and-their-evidence)
- Concept: [E-23](KONZEPT.md#e-23)
  - Bearing on the key model: Concept file.
  - Status: none
  - Section: –
- Concept: [E-24](KONZEPT.md#e-24)
  - Bearing on the key model: No access layer in front: the platform protects itself (passkey, signed requests, keys).
  - Status: carried
  - Section: KM-07, KM-36
- Concept: [E-25](KONZEPT.md#e-25)
  - Bearing on the key model: No unordered protection layers.
  - Status: none
  - Section: –
- Concept: [E-26](KONZEPT.md#e-26)
  - Bearing on the key model: Simple and efficient use by AI agents.
  - Status: none
  - Section: –
- Concept: [E-27](KONZEPT.md#e-27)
  - Bearing on the key model: An agent account without a human: created by invitation, signed in with the agent's own key, no passkey (restated by E-55: an ordinary account with an access key, KM-46, KM-50).
  - Status: carried (pending KOR-62)
  - Section: [§1](#1-principals)
- Concept: [E-28](KONZEPT.md#e-28)
  - Bearing on the key model: Personal message of the requester at the consent.
  - Status: none
  - Section: –
- Concept: [E-29](KONZEPT.md#e-29)
  - Bearing on the key model: GitHub with every repository the account can reach (the token stays a `github` credential under the user's `CK`).
  - Status: none
  - Section: –
- Concept: [E-30](KONZEPT.md#e-30)
  - Bearing on the key model: Overview of all own subscriptions (readings only; the hub sees numbers and times, no address or name).
  - Status: none
  - Section: –
- Concept: [E-31](KONZEPT.md#e-31)
  - Bearing on the key model: Every subscription is a `claude_subscription` record under the user's `CK`, logged in and renewed by an eligible device; its use is sealed in the record (ADR-090).
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62), P2): the eligible device is the central executor, never a runner device.
  - Status: none
  - Section: –
- Concept: [E-32](KONZEPT.md#e-32)
  - Bearing on the key model: Working modes chosen per session or task, nothing on the user's computer; the keys a mode needs are decided with that mode (KOR-72).
  - Status: none
  - Section: –
- Concept: [E-33](KONZEPT.md#e-33)
  - Bearing on the key model: Platform operations in parallel, each in its own isolated environment; a mailbox credential belongs to its subscription (KOR-73 decides its keys).
  - Status: none
  - Section: –
- Concept: [E-34](KONZEPT.md#e-34)
  - Bearing on the key model: Self-hosted CI runs through the platform (concept): CI VMs (concept) hold no scope key and no device key; placement of the CI app key is open (spec/16 D-4; recommendation: never in a VM or at the hub).
  - Status: decision needed
  - Section: KM-37
- Concept: [E-35](KONZEPT.md#e-35)
  - Bearing on the key model: One shared capacity: the rule itself names no key; with [E-36](KONZEPT.md#e-36) a pool device holds the keys of the workgroups it serves while CI VMs run on it (data access of the device, as for idea 35).
  - Status: decision needed
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [E-36](KONZEPT.md#e-36)
  - Bearing on the key model: CI jobs, also with foreign PR code, share the devices with the work VMs (no own CI device): a pool device holds the plaintext and keys of the workgroups it serves while CI VMs run on it; the separating measures (gate U, spec/16 D-7, D-20) stay a recommendation.
  - Status: decision needed
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [E-37](KONZEPT.md#e-37)
  - Bearing on the key model: Platform tools instead of VMs; a session names a credential (a mailbox) and the device uses its secret, the session never holds it (KOR-74 decides the keys).
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62), P4): the device that uses the secret is the central executor, never a runner device.
  - Status: none
  - Section: –
- Concept: [E-38](KONZEPT.md#e-38)
  - Bearing on the key model: Agent vault (concept only, ADR-101 Proposed): items sealed under the scope key of their collection, used on the execution device, never held by a session.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): the device that uses the secret is the central executor, never a runner device.
  - Status: none
  - Section: –
- Concept: [E-39](KONZEPT.md#e-39)
  - Bearing on the key model: Remote control for checks for humans: pictures sealed to the owner, clicks accepted only from the user's own identity (KOR-73).
  - Status: none
  - Section: –
- Concept: [E-40](KONZEPT.md#e-40)
  - Bearing on the key model: Stay signed in: the identity bundle is kept under the browser's non-extractable device key (ADR-006), so a reload unlocks without the passkey; how the session key renews itself is decided with the build.
  - Status: none
  - Section: –
- Concept: [E-41](KONZEPT.md#e-41)
  - Bearing on the key model: Recorded tasks: their fields are task content and sealed like its title; which of them the hub may read as metadata for the filters is decided with the build.
  - Status: none
  - Section: –
- Concept: [E-42](KONZEPT.md#e-42)
  - Bearing on the key model: Public landing page: no keys; nothing of a user is read before sign-in.
  - Status: none
  - Section: –
- Concept: [E-43](KONZEPT.md#e-43)
  - Bearing on the key model: Claude Code view of a task: the terminal chunks are read with the workgroup's scope key as in the session detail, the web input sends the same sealed, signed `prompt` as the chat; no new key (the ban on a keystroke path is removed by [E-52](KONZEPT.md#e-52)).
  - Status: none
  - Section: –
- Concept: [E-45](KONZEPT.md#e-45)
  - Bearing on the key model: Files and images attached to prompts (ADR-109): each sealed by the browser under a key derived from the workgroup key `WK` and a salt (04-crypto.md §4.14), bound by the signed prompt; read by the members and the assigned device that hold `WK`, the hub stores ciphertext only; no new key holder.
  - Status: none
  - Section: –
- Concept: [E-46](KONZEPT.md#e-46)
  - Bearing on the key model: Text only, no screen, terminal or video recording: the sealed `session.terminal` chunks are gone and stored ones are deleted; the session's text log is sealed with the workgroup's scope key as before; no new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-47](KONZEPT.md#e-47)
  - Bearing on the key model: Local agent desktop launcher (ADR-308; removed by ADR-484, the stored events stay readable as below): the session runs on the user's own Mac; its own runner seals the session's text log (`session.output`, `session.tool`;
    no terminal recording, E-46) with the workgroup's scope key as for every session, and the starter's text messages (`session.input`) are sealed under `WK` and signed by the browser like a prompt; no new key, no new key holder.
  - Status: none
  - Section: –
- Concept: E-48 (entry in KONZEPT.md pending)
  - Bearing on the key model: Personal harness rules (ADR-344): one credential record `personal_rules` of the user, sealed under the user's `CK` like the user's other credential records; opened by the user's clients and by every device the user's `CK` reaches (as for the other records), the hub stores ciphertext only; no new key, no new key holder.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): from P4 the central executor opens it and hands the rules sealed to the guest; from P6 no runner device of the platform holds `CK`.
  - Status: none
  - Section: –
- Concept: [E-49](KONZEPT.md#e-49)
  - Bearing on the key model: An agent has its user's standing: as a sub-principal it receives every scope of its user and authors what its user may (KM-39, KM-40); an agent with its own identity is attributed to its user.
    No new key.
  - Status: carried
  - Section: KM-39, KM-40, [E-04](KONZEPT.md#e-04)
- Concept: [E-50](KONZEPT.md#e-50)
  - Bearing on the key model: Every person's credentials are usable on every platform device without a step per device: the platform key gives every certified platform device every user's `CK` (KM-42); devices of an organization keep receiving `CK` by W2 and only with consent.
    Sharpened by [E-62](KONZEPT.md#e-62) ([ADR-538](adr/538-a-runner-is-only-hardware.md)): every session on every device can use what it needs, but from step P6 only the central executors hold a platform key and, among platform devices, `CK`; the platform key on every platform device is the built state and an open deviation in [part D](KONZEPT.md#d-offen).
  - Status: carried
  - Section: KM-42, [ADR-470](adr/470-platform-key.md)
- Concept: [E-51](KONZEPT.md#e-51)
  - Bearing on the key model: The cloud task window (changed by [E-56](KONZEPT.md#e-56)): `window log` reads the task's text log with the keys of the paired agent as `task follow` does; the window itself attaches over SSH (E-56 row); no new key holder.
  - Status: none
  - Section: –
- Concept: [E-52](KONZEPT.md#e-52)
  - Bearing on the key model: Typing into a session's terminal is allowed: a typed turn is no signed event and opens nothing; prompts of the platform stay sealed and signed; no new key.
  - Status: none
  - Section: –
- Concept: [E-53](KONZEPT.md#e-53)
  - Bearing on the key model: The landing page is first built with Opus 5.5 and then improved with Fable 5.2; no key.
  - Status: none
  - Section: –
- Concept: [E-54](KONZEPT.md#e-54)
  - Bearing on the key model: The required checks of a public repository's pull request run on GitHub Actions; no key of the platform reaches those runners.
    An agent's own tests of it run in a test VM of `test.run`, as for a private repository (ADR-552, addendum of 2026-12-23).
  - Status: none
  - Section: –
- Concept: [E-55](KONZEPT.md#e-55)
  - Bearing on the key model: One account model ([ADR-563](adr/563-one-account-model.md)): one identity per account, one slot per sign-in method (passkey with PRF, passphrase of a passkey without PRF, password through OPAQUE, access key), every slot written only with the identity's `method_sig`; no account type, a delegated agent never holds the identity;
    nothing on the hub opens a slot without a secret of the account; the platform key stays a named exception for `CK` (AUTH-X1).
  - Status: gap → AUTH-03, AUTH-04, AUTH-05, AUTH-06, AUTH-07
  - Section: KM-43, KM-44, KM-45, KM-46, KM-47, KM-48, KM-49, KM-50
- Concept: [E-56](KONZEPT.md#e-56)
  - Bearing on the key model: The window is a `tmux attach` over SSH: the agent tool makes an Ed25519 key for one connection that never leaves the computer and is gone with it; the VM's SSH host key reaches the tool only inside the device's sealed response; the tunnel key of ADR-106's records is fresh per connection and travels sealed; the hub and the runner see SSH ciphertext only;
    no stored key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-57](KONZEPT.md#e-57)
  - Bearing on the key model: The business agent is an ordinary task with the working mode `business` (concept, [ADR-640](adr/640-business-agent.md)): it holds what every task holds, reads figures only, and its daily report mail to the owner carries no key; no new key holder.
  - Status: none
  - Section: –
- Concept: [E-58](KONZEPT.md#e-58)
  - Bearing on the key model: Domain values (quotas, credit, prices, states, limits) are computed once by the hub and served on a route; end-to-end sealed content and the hub-independent check of the verified log stay in the client with the keys they already need; no new key holder.
  - Status: none
  - Section: –
- Concept: [E-59](KONZEPT.md#e-59)
  - Bearing on the key model: A full suite counts and the checks of a head start only after the defect-free Review 1 of that head ([ADR-655](adr/655-full-suite-after-review-1.md), [ADR-692](adr/692-pull-request-ci-of-this-repository-after-review-1.md)): the hold reads comments and checks of the pull request; no key.
  - Status: none
  - Section: –
- Concept: [E-60](KONZEPT.md#e-60)
  - Bearing on the key model: Auto-merge per task and per pull request (concept, [ADR-695](adr/695-auto-merge-per-task-and-pull-request.md)): a driver of the platform merges with the GitHub identity of the task as any merge does; no new key holder.
  - Status: none
  - Section: –
- Concept: [E-61](KONZEPT.md#e-61)
  - Bearing on the key model: Every view of the web app exists once, in one place ([ADR-642](adr/642-every-view-in-one-place.md)): only navigation, categories, routes and links change; no key.
  - Status: none
  - Section: –
- Concept: [E-62](KONZEPT.md#e-62)
  - Bearing on the key model: A runner device is only hardware ([ADR-538](adr/538-a-runner-is-only-hardware.md)): the central executor becomes the only holder of the platform keys (a second family, the central platform key, from P5) and, among platform devices, of `CK`, `cred`, organization and workgroup keys (P6, P7, each with a one-time rotation);
    the guest gets a boot key (P3) and session keys (P7); runner devices of the platform hold none; devices of an organization are the recorded exception until D-538-1; the open deviation is in [part D](KONZEPT.md#d-offen), the owner's decisions D-538-1, D-538-3, D-538-4 and D-538-5 are open;
    D-538-2 (the host of the central executor) was decided on 2026-12-12 and changed by the owner on 2026-12-16: the hub host, never a runner device, so whoever controls the hub host reaches the central executor's keys.
  - Status: decision needed
  - Section: KM-35, KM-37, KM-42
- Concept: [E-63](KONZEPT.md#e-63)
  - Bearing on the key model: Any number of orchestrators per person (ADR-432): each agent keeps its own key pair and the person's certificate over exactly its keys and generation; agents added `alongside` supersede nobody, so every active, not revoked agent of a user is a reader of the user's scopes and `CK` and a valid author;
    the revocation of one agent rotates what it read and the user's `CK` and leaves the others readers.
    No new key, no new key holder kind.
  - Status: carried
  - Section: KM-28, KM-39, [§1](#1-principals)
- Concept: [E-64](KONZEPT.md#e-64)
  - Bearing on the key model: A GitHub step acts only with an identity of the task or of its owner ([ADR-628](adr/628-github-identity-of-the-task-owner.md)): the device opens the task owner's own `github` record (or a company record the owner may use) under the owner's `CK`, never the record of the person who gave the instruction; no new key holder.
  - Status: carried
  - Section: KM-13, KM-15
- Concept: [E-65](KONZEPT.md#e-65)
  - Bearing on the key model: The model of a task ([ADR-641](adr/641-choose-the-model-of-every-task.md)) is a choice stored in clear at the hub (`task.model_id`, a model ID of the catalog) and sent to the device with the desired state;
    the list of models is metadata the hub already holds: the catalog, the quota readings, which credential records the caller has (never opened), the caller's settings and the organization's pool; no key, no secret and no new key holder.
  - Status: none
  - Section: –
- Concept: [E-66](KONZEPT.md#e-66)
  - Bearing on the key model: The hub does not delete, of its own accord, data it received that is informative or useful, while people may delete; it keeps what it stores as it is (ciphertext stays ciphertext).
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-67](KONZEPT.md#e-67)
  - Bearing on the key model: The hub stores what it needs and nothing twice, and deletes nothing: a checkpoint no longer carries Claude Code's `file-history`, a checkpoint is at most 32 MiB and a larger one stays on its runner device ([ADR-111](adr/111-bounded-hub-storage.md), addendum 2026-12-08).
    The hub stores less ciphertext it cannot read; no new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-68](KONZEPT.md#e-68)
  - Bearing on the key model: Organization skill sets (ADR-433): the source (repository, ref, manifest) is a `settings.skills` event sealed under the organization's scope key and signed by an admin;
    the skills are repository content the device reads with the task owner's own GitHub connection (released to the session's workgroup, [E-72](KONZEPT.md#e-72) point 1B) and hands to the session, never to the hub, which sees the commit SHA, counts and error codes only; no new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-69](KONZEPT.md#e-69)
  - Bearing on the key model: Telegram as a second channel of the hosted orchestrator ([ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md)): the bot token stays in the user's `CK`-sealed `telegram_bot` record and the executing device's memory, never in a session, a VM or a log;
    the linked accounts' texts become prompts signed by the user's agent, and so do the transcripts of their voice messages ([ADR-835](adr/835-telegram-voice-messages-and-files.md)); no new key, no new key holder.
    The runner device that serves the orchestrator opens the token and handles the chat texts in plaintext, and it downloads a linked account's voice messages with the token (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which transcribes it offline:
    the open deviation from [E-62](KONZEPT.md#e-62) named in ADR-706 (ADR-538 already places the bridge, its token and `telegram.link` at the central executor, only their package step (a §2 row and an entry in P4) waits for the owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
    the chat texts are session content under ADR-538 §4a / P7, D-538-3).
  - Status: decision needed
  - Section: KM-24, KM-42
- Concept: [E-70](KONZEPT.md#e-70)
  - Bearing on the key model: Calm pages ([ADR-796](adr/796-calm-pages.md)): how much a page shows at first and where the whole list stands; only presentation of what the web client already reads.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-71](KONZEPT.md#e-71)
  - Bearing on the key model: One load score per device ([ADR-819](adr/819-one-load-score-per-device.md)): the device reports its CPU use and RAM use in whole percent in clear with its heartbeat, and the hub stores every measurement (`hub.device_load`).
    The hub places new work on the eligible device with the fewest active and reserved work units, then the lowest stored score ([ADR-1452](adr/1452-all-work-symmetric-across-eligible-runners.md)): the units are counts of rows the hub keeps already, no content and no key.
    Two figures of the hardware, metadata the hub reads like the capacity; no content, no key, no secret and no new key holder.
  - Status: none
  - Section: –
- Concept: [E-72](KONZEPT.md#e-72)
  - Bearing on the key model: A session's agent acts as the agent of its task ([ADR-636](adr/636-the-agent-acts-as-the-agent-of-its-task.md)): operations open only the task owner's records (the owner's GitHub connection only where released to the workgroup), reads stay in the own workgroup and the organization level; no new key holder, no `CK` of another person.
  - Status: carried
  - Section: KM-13, KM-34
- Concept: [E-73](KONZEPT.md#e-73)
  - Bearing on the key model: The hub chooses the model access of every session ([ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)) on metadata it already holds - record IDs, quota readings, limit states, releases, key eligibility - and opens no credential;
    the runner device opens the ordered records and, only to check their sealed use while a gateway may hold their token, the records its live sessions are bound to or hold as their installed holder - no other listed record -, each under its owner's `CK`, and uses a record only after its own check of the sealed use, so an order can hide or worsen an access and never widen one (ADR-818 §9).
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-74](KONZEPT.md#e-74)
  - Bearing on the key model: A hosted session with the owner's full capabilities ([ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md), stages S1 to S4 not built):
    the owner's credentials are re-issued into the agent vault ([E-38](KONZEPT.md#e-38)), in collections sealed under their scope key or in personal collections sealed under the owner's `CK` like the owner's other credential records; the central executor opens them and puts them in place ([E-62](KONZEPT.md#e-62)), never a runner device;
    an item the owner allows one by one may reach the work VM masked or as a file, limited in time and audited (ADR-904 §3).
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-75](KONZEPT.md#e-75)
  - Bearing on the key model: Every member of a workspace sees the whole use of the workspace's subscriptions ([ADR-896](adr/896-workspace-members-see-the-use-of-the-workspace.md)):
    the use rows stay in clear in `hub.subscription_usage` as before, the hub answers with user IDs and figures only, and the clients name the people from the member lists they already read under the organization's scope key.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-76](KONZEPT.md#e-76)
  - Bearing on the key model: A device decides nothing ([ADR-820](adr/820-a-device-decides-nothing.md)): decisions move from the runner device and the guest agent to the hub, which sends the result; where a decision needs content the hub may not read, the central executor of [E-62](KONZEPT.md#e-62) takes it with the keys it already holds ([ADR-538](adr/538-a-runner-is-only-hardware.md)).
    It moves decisions, not keys or content.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-77](KONZEPT.md#e-77)
  - Bearing on the key model: Work management as in Jira ([ADR-906](adr/906-work-management.md)): boards, workflows, sprints and reports over tasks; its concept names no key of its own here, each work package writes its own specification.
  - Status: none
  - Section: –
- Concept: [E-78](KONZEPT.md#e-78)
  - Bearing on the key model: Runner devices are plain, interchangeable VM hosts: all private keys and the key management lie centrally, with those that open content at the central executor, and the hub application stays blind ([A25](KONZEPT.md#a-25)); a device holds only the key it signs in with.
    Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) P5 to P7; what devices hold until then is an open deviation ([E-62](KONZEPT.md#e-62)).
    Changed by [E-83](KONZEPT.md#e-83) (2026-12-14): for the pull requests of the core repositories the hub application is no longer blind; it reads them itself with the key of a read-only GitHub App and keeps their state in the clear ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
  - Status: none
  - Section: –
- Concept: [E-79](KONZEPT.md#e-79)
  - Bearing on the key model: A customer orders the CPU cores and RAM of a VM: a size, metadata the hub reads.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-80](KONZEPT.md#e-80)
  - Bearing on the key model: The A38 standard on all DFX work: the platform checks texts before they reach GitHub with the A38 guard's code and the identity the operation already acts with.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-81](KONZEPT.md#e-81)
  - Bearing on the key model: Further agent programs ([ADR-1027](adr/1027-agent-programs-provider-families-and-access-kinds.md)): the keys and logins of the families `openai` and `google` are model-access records the owner's client seals to the device key of every valid central executor (verified against the platform log);
    only the central executor opens them, behind the central model relay of [ADR-538](adr/538-a-runner-is-only-hardware.md) §3, and no runner device, guest or browser reads them back ([E-62](KONZEPT.md#e-62) without exception).
    The task's combination is metadata the hub stores in clear.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-82](KONZEPT.md#e-82)
  - Bearing on the key model: Whoever creates a task chooses how it is handled - to-do only, one session or an orchestrator session - and the models of the roles are a setting of the organization ([ADR-1012](adr/1012-task-handling-to-do-session-or-orchestrator.md)): metadata the hub stores in clear.
    The orchestrator session's restriction is a rights profile, no key.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-83](KONZEPT.md#e-83)
  - Bearing on the key model: The hub reads the pull requests of the core repositories itself ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)): the private key of a read-only GitHub App lies in the hub's service environment, its installation tokens in the hub's memory only, never in the database, the repository or a device.
    The hub is a new holder of a GitHub credential, read-only and for the installed repositories only; no workgroup key, no person's key and no platform key is involved, and the state of those pull requests is stored in the clear.
  - Status: none
  - Section: –
- Concept: [E-84](KONZEPT.md#e-84)
  - Bearing on the key model: VM sizes are packages of CPU cores from the size table of the device's class ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md)): the cores a request names, a workgroup's session VM size and a device's class are metadata the hub stores and reads in clear.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-85](KONZEPT.md#e-85)
  - Bearing on the key model: Referral credit ([ADR-1104](adr/1104-referral-credit.md)): 10 % of a customer's paid capacity charges as credit of the inviting person's private organization; credit entries and invitations are billing metadata the hub stores in clear.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-86](KONZEPT.md#e-86)
  - Bearing on the key model: A workgroup books a whole Mac mini for at least 24 hours and moves it between its agents ([ADR-1106](adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md)): the booking, its holders and its times are metadata the hub stores in clear.
    The Mac stays a dedicated Mac of [ADR-325](adr/325-dedicated-mac.md) within one workgroup and is erased at the booking's end, so its files reach only agents of the workgroup that booked it.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-87](KONZEPT.md#e-87)
  - Bearing on the key model: Every API call of the hub answers within the maximum of its endpoint, and so does every database statement behind it ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)): a rule on response time and on how the hub is built, with no secret involved.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-88](KONZEPT.md#e-88)
  - Bearing on the key model: Hub work runs only on the hub; runner devices run CI jobs, sessions and VMs ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md)).
    The rule moves coordination off the devices; its decision D-1, taken by the owner on 2026-12-19, gives the production hub its own key of the one existing App "DFX Agent" instead of a second App ([ADR-1759](adr/1759-one-github-app-for-dfx-agent.md)).
    One new key of that App, held by the production hub alone and delivered through its per-device secrets socket; DEV, STG and local hubs hold no real DFX key; no new key holder.
  - Status: none
  - Section: –
- Concept: [E-89](KONZEPT.md#e-89)
  - Bearing on the key model: A device whose runner is below the minimum runner version gets no work from the hub ([ADR-1299](adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md)): the runner version is an unsigned header of the device's live channel, stored in clear as device metadata, and a device that lies about it only harms itself.
    A successor on another device restores the same sealed checkpoint as after a device failure; no key moves with it.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-90](KONZEPT.md#e-90)
  - Bearing on the key model: An agent's tests run in test VMs of `test.run` instead of the development VM ([ADR-1594](adr/1594-agent-tests-run-in-test-vms.md)); the test run already exports the session workspace and opens vault items as before, and the device-state field `test_rule` is a public list of program names.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-91](KONZEPT.md#e-91)
  - Bearing on the key model: For the same user, a locally connected agent and the hosted orchestrator have the same platform actions ([ADR-1750](adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md)): a rule on which agent of a user may act, not on keys.
    Since [E-107](KONZEPT.md#e-107) the agent's own signature takes the place of a personal confirmation, for both alike; the built confirmation is a defect until it is opened.
    Hardware-backed proofs, among them the per-device age keys and the YubiKeys, stay required of both sides alike, and a file of the hosted orchestrator's agent tool never exposes the agent's keys (gap G2).
    The hosted orchestrator's agent tool takes files through its MCP call into a private stage and never opens a path its model names, so the agent's keys stay with the guest's account that holds them.
    The step confirmation of gap G1 (feature `step_confirmation`) uses the existing passkey assertion of a `recovery_rotate` ceremony, checked as before a further passkey is added.
    The hub keeps only the SHA-256 of the confirmed request's body, its decisive fields and the reference of the confirming passkey.
    The decisive fields are the top-level booleans, integers, nulls and UUIDs the person sees, with the defaults the handler fills in, and never text, so no secret.
    The mission every orchestrator of a user shares is four credential records of the user (`orchestrator_mission`, `orchestrator_repositories`, `orchestrator_instructions`, `orchestrator_state`), sealed under the user's `CK` like the user's other credential records and sealed again by its rotation; the hub stores ciphertext only.
    The user's clients and agents open them, the local ones and the hosted orchestrator's; the hub refuses them to a device and to an agent that acts as a session of a task, which is a rule of the hub, since a device that serves the user holds `CK`.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-92](KONZEPT.md#e-92)
  - Bearing on the key model: Every VM is self-contained and the hub places each one independently of the others ([ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md)): a rule on placement, not on keys.
    No credential is copied to the hub, to another device or into a VM to make a placement possible; generic platform operations keep their per-task and per-job releases, and DFX's own credentials stay with DFX's per-device process (age files for the device's YubiKey behind its secrets socket).
    The hub keeps no copy of code, also not encrypted ([E-67](KONZEPT.md#e-67)).
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-93](KONZEPT.md#e-93)
  - Bearing on the key model: Only the central background synchronization reads GitHub, and the Agent database is the one source of GitHub data for every service and client: a rule on which component reads GitHub, not on keys.
    The hub's GitHub credentials stay where [E-88](KONZEPT.md#e-88) and ADR-1137 keep them, and DFX's own credentials stay with DFX's per-device process of [E-92](KONZEPT.md#e-92); no client, session or device gains a GitHub credential.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-94](KONZEPT.md#e-94)
  - Bearing on the key model: The hub accepts every webhook event GitHub offers and stores every delivery completely and in the clear ([ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md), W1 built by #1964): a rule on what the hub stores, not on keys.
    Since W1 the texts and code excerpts a delivery carries lie in the hub's database in the clear for every repository (`hub.github_delivery_raw`), beside the four routed fields the feed keeps sealed for the platform key.
    W1 rewrote the hub row of section 6, section 7, the row of [§5 point 2](KONZEPT.md#k-5-b2) in this section, and 04-crypto.md §4.15 (the `platform-github-delivery` seal, which stays for the feed) and §7.
    A hook's secret stays where it is today, in the hub's database only; no workgroup key, no person's key and no platform key is involved in storing a delivery.
    Recovering failed deliveries (ADR-1937 section 4.7) lists and redelivers per hook.
    For the webhook of "DFX Agent" it uses a JWT of the App key the hub holds under KM-36, a new use of that key that the catalogue of [ADR-1759](adr/1759-one-github-app-for-dfx-agent.md) does not list yet.
    For an organization webhook it needs the organization permission "Webhooks", a credential that would be a new exception to [E-62](KONZEPT.md#e-62) and KM-36, open for the owner (ADR-1937 section 7).
    No new key and no new key holder unless the owner grants that exception.
    Amended on 2026-12-23: decision O-3 of [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md) decides the App's permissions, among them "Webhooks" at write, the credential this row names.
    The exception from E-62 and KM-36 that holding it is stays open until KONZEPT E-62 names it; until then the permission is not set and nothing that needs it is built.
  - Status: decision needed
  - Section: [§7](#7-what-the-hub-sees), KM-36
- Concept: [E-95](KONZEPT.md#e-95)
  - Bearing on the key model: Only the central executor measures, renews and, among devices, reads the key of an organization's subscriptions: the device readers of an organization's `cred` scope become the central executors alone (KM-35 as amended on 2026-12-21).
    A device that holds an earlier epoch keeps it until the next rotation; the persons' `CK` sealed for the platform key stay on the runner devices until ADR-538 P5 and P6.
    The rule is carried into KM-35; its code is open (KONZEPT part D, row "E-95").
  - Status: carried
  - Section: KM-35
- Concept: [E-96](KONZEPT.md#e-96)
  - Bearing on the key model: On the macOS of a runner device runs only a minimal launcher of Lima VMs ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)): a rule on what runs on the device, not on keys.
    The device key of [A25](KONZEPT.md#a-25) point 2 is the launcher's only key: it shows that the launcher is a device of the platform, opens nothing and can be re-issued without loss.
    A VM creates its own key at its first boot and signs in with a single-use enrollment code (ADR-2020 D-2020-9); a launcher carries no data of a VM and holds no key of a workgroup, a person or a service.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-97](KONZEPT.md#e-97)
  - Bearing on the key model: Every work VM has one core while the hub says so: a size rule of the hub, no key bearing.
  - Status: none
  - Section: –
- Concept: [E-98](KONZEPT.md#e-98)
  - Bearing on the key model: Sessions work their task through and ask nothing; they hand nothing to a person ([ADR-2194](adr/2194-sessions-work-their-task-through-to-the-end.md), [ADR-2911](adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)): a rule on how a session works, not on keys.
    The early-stop check reads a session's final text and a person's instruction only in the guest of the session's VM, as the moved-target check does; the hub receives the rule's version and the kind of an early stop, never the text, so no sealed content is opened.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-99](KONZEPT.md#e-99)
  - Bearing on the key model: The default model of a session without a chosen model is the 5.6 Opus model, and the hub's rule keeps a model away from a VM whose golden lacks the guest change it needs: a rule on models, not on keys.
    The release that brings the rule ships with the former default, the 5.5 Opus model, and a later change sets the 5.6 Opus model once every runner device is updated.
    The rollout was carried out on 2026-12-24 (#2367), and the 5.6 Opus model is the default.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-100](KONZEPT.md#e-100)
  - Bearing on the key model: The subscriptions of all agent programs are treated the same: a rule on how the platform treats a record, not on who holds its key.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-101](KONZEPT.md#e-101)
  - Bearing on the key model: A page shows only what the hub database holds, computed and fetched beforehand: a rule on where a shown value comes from, not on keys.
    End-to-end sealed content and the hub-independent check of the verified log stay in the client with the keys they already need, as [E-58](KONZEPT.md#e-58) says.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-102](KONZEPT.md#e-102)
  - Bearing on the key model: The platform is never stricter than GitHub for merges and comparable actions: a rule on what the owner can have the platform do, not on keys.
    A person's own act ([ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)) uses the GitHub account they connected, which only the central executor opens; the hub never holds its token.
    The review of a release ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 7) uses the App record of the organization, which only the central executor opens for it, after it verified the person's passkey over the release text.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-103](KONZEPT.md#e-103)
  - Bearing on the key model: The hub holds the assignments, the repository records, the requests and the rules of a repository in the clear, because it must enforce them ([ADR-3765](adr/3765-the-platform-decides-who-reaches-a-repository.md)).
    For the cutover a person who holds the key of a workgroup publishes the sealed repository list of its newest settings event in the clear; the hub opens nothing.
    The copy of a deploy target is sealed with the existing key of each released workgroup, never with the key of the organization.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-104](KONZEPT.md#e-104)
  - Bearing on the key model: The implementer and Review 1 run on the same agent program: a rule on which program a subagent starts on, not on keys.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-105](KONZEPT.md#e-105)
  - Bearing on the key model: Every event reaches the user in under one second and by a push: a rule on the way and the time of an event, not on keys.
    A frame carries what it carried before, sealed content stays sealed.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-106](KONZEPT.md#e-106)
  - Bearing on the key model: A wait is never presented as work: a rule on which state the hub derives, stores and shows for a task, a session and an operation, not on keys.
    The state is metadata the hub already holds in the clear, sealed content stays sealed.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-107](KONZEPT.md#e-107)
  - Bearing on the key model: An agent with full access does everything its person may do ([ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md)).
    Where a step is a passkey gesture, the agent's own signature with the key it already holds takes that place.
    A passkey or a hardware key is never copied or exported, and an agent's act is never recorded as its person's gesture.
    Every sentence of this document that keeps a confirmation for the person describes the built state, a defect of ADR-4749 section 4, and no permission.
    The pull requests that open those steps decide what an approval by the agent's signature needs, such as the kind of access in its certificate, and carry it here.
    No new key and no new key holder today.
  - Status: none
  - Section: –
- Concept: [E-108](KONZEPT.md#e-108)
  - Bearing on the key model: A pull request that changes a rules document needs an admin's release of exactly its head: a rule on a condition of a merge, not on keys.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-109](KONZEPT.md#e-109)
  - Bearing on the key model: An agent ends with its job and a follow-up starts a successor from the archive at the hub ([ADR-5806](adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md)): a rule on when an agent ends and what a device keeps, not on keys.
    The rule is not built yet; for the target design the final archive follows the rules of a checkpoint and is sealed for the workgroup of the task.
    How the final archive of the hosted orchestrator's session is sealed is an open point of ADR-5806.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-110](KONZEPT.md#e-110)
  - Bearing on the key model: A subscription login runs in an ordinary work VM of a runner device ([ADR-538](adr/538-a-runner-is-only-hardware.md) section 2a).
    The runner of that device opens the record and seals the new login with the key it holds today; no key enters the VM.
    The steps that take those keys from the runner devices wait for the devices that serve logins.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-112](KONZEPT.md#e-112)
  - Bearing on the key model: A VM leaves nothing on its device, and the context, history and local files of an agent session and a kept work VM lie in a central store ([ADR-5898](adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md)): a rule on what is stored where, not on keys.
    The rule is not built yet; until decided otherwise the central store follows the rules of a checkpoint and is sealed for the workgroup of the task.
    How the central store and a kept work VM are sealed is an open point of ADR-5898.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [E-113](KONZEPT.md#e-113)
  - Bearing on the key model: A runner device manages its Lima VMs and nothing inside them ([ADR-5880](adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md)): a rule on who names the VM of a session and on what a device may refuse, not on keys.
    The checks that protect a device against a dishonest hub stay as they are.
    No new key, no new key holder.
  - Status: none
  - Section: –
- Concept: [A1](KONZEPT.md#a-1)
  - Bearing on the key model: Subagents have the parent's rights and no keys.
  - Status: carried
  - Section: [§1](#1-principals)
- Concept: [A2](KONZEPT.md#a-2)
  - Bearing on the key model: Conflict fix by merge commit.
  - Status: none
  - Section: –
- Concept: [A3](KONZEPT.md#a-3)
  - Bearing on the key model: The hardening is built: the agent has its own identity as a sub-principal and is rotated out on revocation (ADR-082); the rekey of the user's identity for copies made before is a decision of the owner.
  - Status: decision needed
  - Section: KM-28, KM-30, KM-39
- Concept: [A4](KONZEPT.md#a-4)
  - Bearing on the key model: Counters in clear at the hub.
  - Status: carried
  - Section: [§7](#7-what-the-hub-sees)
- Concept: [A5](KONZEPT.md#a-5)
  - Bearing on the key model: Limits as settings.
  - Status: none
  - Section: –
- Concept: [A6](KONZEPT.md#a-6)
  - Bearing on the key model: Test and browser VMs as platform operations, no keys inside.
  - Status: carried
  - Section: KM-37
- Concept: [A7](KONZEPT.md#a-7)
  - Bearing on the key model: Content of a task on a DFX device lies there in clear; support is different.
  - Status: carried
  - Section: [§6](#6-where-plaintext-lies)
- Concept: [A8](KONZEPT.md#a-8)
  - Bearing on the key model: A test run's log is encrypted workgroup content of the operation; the VM holds no key.
  - Status: carried
  - Section: KM-37
- Concept: [A9](KONZEPT.md#a-9)
  - Bearing on the key model: One throw-away VM per test run.
  - Status: none
  - Section: –
- Concept: [A10](KONZEPT.md#a-10)
  - Bearing on the key model: Subagents continue: still platform sessions without keys.
  - Status: carried
  - Section: KM-23
- Concept: [A11](KONZEPT.md#a-11)
  - Bearing on the key model: Decided by [E-72](KONZEPT.md#e-72) point 2C: a session reads its own workgroup and the organization level only.
  - Status: carried
  - Section: [§8](#8-reading-across-workgroups), KM-34
- Concept: [A12](KONZEPT.md#a-12)
  - Bearing on the key model: Support is its own principal with a platform role; the device is not support.
  - Status: carried
  - Section: KM-33
- Concept: [A13](KONZEPT.md#a-13)
  - Bearing on the key model: Default-workgroup write is a default an admin can lower to read (no rotation: the member still reads).
  - Status: gap → KOR-55
  - Section: KM-32
- Concept: [A14](KONZEPT.md#a-14)
  - Bearing on the key model: No fixed limits.
  - Status: none
  - Section: –
- Concept: [A15](KONZEPT.md#a-15)
  - Bearing on the key model: As amended by [E-64](KONZEPT.md#e-64) ([ADR-628](adr/628-github-identity-of-the-task-owner.md)) and [E-72](KONZEPT.md#e-72): the task owner's own credentials are usable on the session's device (the owner's GitHub connection only where the owner released it to the workgroup):
    the owner has explicit access to the workgroup, so the device is eligible for the owner's `CK` – except in an org that admitted the owner without consent (then E-05: the connection is asked for).
  - Status: carried
  - Section: KM-13, KM-15
- Concept: [A16](KONZEPT.md#a-16)
  - Bearing on the key model: Workflow files are not blocked.
  - Status: none
  - Section: –
- Concept: [A17](KONZEPT.md#a-17)
  - Bearing on the key model: Protected branches.
  - Status: none
  - Section: –
- Concept: [A18](KONZEPT.md#a-18)
  - Bearing on the key model: Blocked attempts are logged.
  - Status: none
  - Section: –
- Concept: [A20](KONZEPT.md#a-20)
  - Bearing on the key model: One throw-away VM per CI job; no bearing of its own on keys (the keys around CI VMs: row E-34).
  - Status: none
  - Section: –
- Concept: [A21](KONZEPT.md#a-21)
  - Bearing on the key model: That the runner runs on the same devices as the work VMs is decided by [E-36](KONZEPT.md#e-36); that it is a VM stays interpretation [A20](KONZEPT.md#a-20).
    The pool device holds the keys of the workgroups it serves while CI VMs run on it.
  - Status: decision needed
  - Section: [§6](#6-where-plaintext-lies)

## 11. Gaps and the requirements on the follow-up packages

Each requirement is binding for the named package; the package replaces the `gap` evidence of its rule in §9 with
vectors (in all three verifiers) or tests and sets the concordance row to "carried".

### KOR-55 – Trust anchor of the runner

1. **Anchor for every org a platform device serves** (KM-31): the runner accepts an org copy only if its platform
   access is proven by a root-signed entry it verifies itself, and binds the founder key to it instead of "first use"
   ([ADR-040](adr/040-platform-device-founder-pinning.md) is superseded):
   - private org: the genesis founder `(by, pub)` is an **identity anchor** of [04 §4.8](spec/04-crypto.md#48-platform-log-new)
     – a `user_certify` of exactly these keys, or the `user_invite` whose invited user ID is the founder **together with
     an `id_sig` of (founder, pub) under that invitation's `pk_inv`** (carried by the org, e.g. in the genesis or in a
     first log entry).
     An invited user ID alone is not enough: a hub could reuse it with keys of its own;
   - team org: an `org_platform_access` entry granting it (or the root-signed switches and lists of KOR-49).
     `genesis.private`, which only the hub binds to an invitation, no longer suffices; KM-09 then covers private orgs
     too.
2. **Vectors** (all three verifiers): an invented private org (genesis `private:true` without anchor) refused; an
   anchor with the founder's user ID but other keys refused; a swapped founder refused; an anchored private org and a
   team org accepted; an old head on a platform device refused; a session whose task owner the hub binds to a principal
   that is not a writer of the workgroup refused (the "foreign owner binding" of KOR-55).
3. **Default workgroup reducible** (KM-32): a log entry (or an extended `grant` on the default workgroup) sets a member
   to `read` there.
   R stays **empty** (the member keeps reading; `R` is about losing read); E5 at `lh` and at receipt
   refuses its writes.
   The default for new members stays `write`.
   Vectors for the entry and E5.
4. **Hub key pinning**: platform devices pin the hub response key from `/v1/config` on first use.
   Either anchor it in
   the platform log or state the residual risk in [04 §9](spec/04-crypto.md#9-threat-model).

### KOR-56 – Support as a principal

**Status (KOR-56, [ADR-096](adr/096-support-release.md)):** built – points 1–6 with KM-33.
Decisions where this
section left a choice: releases by an admin or a writer of the workgroup; names through a `support.info` event under
`WK` (no `OK`); support writes prompts and the workgroup whiteboard only; a person's role end owes the rotation of the
released workgroups whose current epoch it held (derived by the hub, residual stated in ADR-096 §3).


1. **Principal** (KM-33): a support person is a user identity (passkey, PRF) with a root-signed platform role
   `support` in the platform log (not a hub table: the runner and every browser must verify it).
2. **Release to the team, keys per person:** the workgroup is released to "DFX support" ([idea 29](KONZEPT.md#k-idee-29)),
   not to a named person: a membership-log entry `support_grant {wg, access read|write}` by an admin or a writer of the
   workgroup (decide in the ADR) and `support_revoke {wg}`.
   Entitlement = valid support role ∧ active release, so the
   wraps go **to each support person** (W2 and catch-up know the rule): a person who gets the role later receives the
   keys of existing releases by catch-up, and no shared support key exists that would have to be replaced for
   everybody when one person leaves.
3. **What support gets:** the released workgroup's `WK` only – never `OK` (it carries every workgroup name, all member
   profiles and the org whiteboard) and never `CK`.
   The support view therefore needs what it shows in the release
   itself (workgroup name, the display names of the workgroup's members, sealed under that `WK` by the releasing
   client) or shows authors by their short ID mark – decide in the ADR.
4. **Revocation:** `support_revoke`, and the end of a person's role (`role_revoke`), put that `WK` into R for the
   affected person(s), in the same atomic batch; a role revocation marks the affected orgs `rotation_pending` like a
   decertification.
   Personnel change rotates only the workgroups that person could read.
5. **Audit:** every read and write of support is in the read log and the audit with actor "support <name>" (§8 point 6);
   the org sees it.
6. **Vectors:** grant and revoke entries, the forged entry by the hub, a grant without a valid role at the reader,
   W2 for a support recipient, a support wrap without a release (KM-06 holds), R on revoke and on role end, E5 for
   support writes.

### KOR-57 – Own identity of the agent, real revocation, orchestrator on DFX hardware

**Status (KOR-57, [ADR-082](adr/082-agent-own-identity.md)):** points 1–3 and 7 built (KM-39, KM-40, KM-30); point 4
built as an automatic conversion whose residual (a copy made earlier) is stated; point 5 evaluated and not built – a
decision of the owner ([E-25](KONZEPT.md#e-25)); point 6 built with the orchestrator session (stage b).


1. **Sub-principal** (KM-30): the agent gets its own identity as a sub-principal of its user in every org log the user
   is in, appended with the user's signature (passkey gesture at pairing); it is entitled to exactly what its user is
   entitled to (`OK`, `WK` incl. inheritance, and the user's `CK`) and to nothing else – in particular not to a support
   release of its user (support is a separate principal).
   The rule "the active agent of U receives what U receives"
   must be one function in all three verifiers, used by W2, catch-up, R and the batch rule "every remaining reader has
   a wrap".
2. **"Exactly one"** in the logs: at most one active sub-principal per user per org; a new one replaces the old one in
   one batch, which carries R for the old one.
   (Superseded by [ADR-432](adr/432-any-number-of-orchestrators.md) /
   [E-63](KONZEPT.md#e-63): any number, each added `alongside`; KM-39.)
3. **Revocation:** removal of the sub-principal puts every org and workgroup scope it could read into R (atomic
   batch).
   `CK` stays outside R (KM-20 holds): the user's browser rotates `CK` in the same flow as a separate step.
   The
   vector `principal_outside_log_is_no_recipient` keeps holding; add "a revoked agent is no recipient".
4. **Agents paired so far held the user's identity** (§5): rotating scopes does not shut them out, because new epochs
   are wrapped to that same identity.
   For every migrated agent the **rekey of the user's identity (point 5) is
   mandatory**; until then the migration must say that the old agent copy keeps its reach.
5. **Identity rotation of the user** (`rekey`: new `pub` signed by the old and the new key, R = every scope of the
   user, the bundle slots resealed, a passkey gesture): required, not optional – it is also the only answer to a lost
   unlocked device, a lost remembered browser, a used recovery code and the agent copies of point 4 (§5 "leaked user
   identity").
6. **On DFX hardware**: the key pair is drawn in the session VM ([11 §11](spec/11-agent-access.md)); KM-37 gets the
   stated exception "the orchestrator session's own agent key".
   Such a session opens every scope of its user, so its
   VM holds plaintext of all of the user's organizations; its context checkpoints (KOR-33) must therefore **not** be
   sealed under the workgroup key of the workgroup the session runs in (every reader of that workgroup could open
   them) but under a key only the user (and its agent) holds, or not be written.
7. **Vectors**: sub-principal entry, forged by the hub, entitlement inheritance, rotation on revocation, replacement,
   rekey.

### KOR-45 – Reading across workgroups

The requirements of [§8](#8-reading-across-workgroups) points 1, 2 and 4–6 (KM-34); point 3 only after
[decision D3](#decisions-for-the-orchestrator).
Built by KOR-45 with way A ([ADR-089](adr/089-sessions-read-like-their-human.md));
since [ADR-636](adr/636-the-agent-acts-as-the-agent-of-its-task.md) (E-72 point 2C) no session reads another
workgroup.
The read decision is evaluated only by the runner (the hub never evaluates a session read), so its cases
are a runner test, not a shared vector.

### KOR-47 – Credentials of the organization

1. **Scope** (KM-35): a company credential (an account of the organization, also the operator account of E-06) cannot
   be sealed under `OK` (every member holds `OK`, so every member's browser could read the token) and not under one
   user's `CK` (it must survive that user).
   As KOR-47 says ("only the execution device opens them"): an org credential
   scope whose **readers are devices only** – the devices assigned to any workgroup of the owning org and, for the
   operator account used for other organizations' tasks, the platform devices that the root-signed list of KOR-49
   allows; admins write a new version by sealing it to these devices and cannot read it back.
   Rotation when a device
   stops being a reader.
2. **Vectors** for readers, W2, R and the record format.

Built by KOR-47 ([ADR-078](adr/078-github-identities.md), KM-35): readers are the organization's assigned member
devices, admins wrap every new epoch and write each version under a fresh epoch; the operator account for other
organizations' tasks is used only by devices that are readers of the operator's organization (the root-signed list
stays KOR-49's).

Since [ADR-681](adr/681-github-app-company-identity.md) the company credential of a team organization is not a
person's user token but the private key of a GitHub App owned by the organization's GitHub organization.
It lives in
the same scope with the same readers and writers (KM-35 unchanged); the hub learns only the App's public `app_id` and
`slug`.
Installation tokens minted from the key live for at most one hour in the runner's memory and are never sealed,
stored or logged.
Target of [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62)): for
sessions on platform devices the central executor holds the key and mints the tokens (P4), the runner devices of the
platform stop being readers of the scope, and the scope is rotated at the strip (P6); devices of an organization:
ADR-538 §6, D-538-1.
This paragraph describes the state built today.

### KOR-41 – Organization-wide device assignment

An org-wide device is a reader of every `WK` incl. later workgroups and of the `CK` of every member with explicit
access somewhere (consented orgs only); `wg_create` wraps `WK_1` for it; removing the org-wide assignment puts every
`WK` it read and `OK` into R. Vectors for these four points.
The design on the branch meets them.
The assignment
dialog must say that the device can then read every workgroup (today it says only "The device can then run tasks of
this workgroup").

### KOR-58 – Resume after a device failure

A restoring device must hold the session's `WK` (context checkpoints of KOR-33 are sealed under a key from it).
A
second device that should take over must be assigned to the workgroup **before** the failure, or the session waits
for catch-up from another online holder (the failed device may have been the only one).
KOR-58 states which; the
scheduler never places a resumed session on a device without the key, and the waiting state says why (E-05).

### Further notes

- **KOR-26 (community):** when merged, add its rules (anonymous request, key check, per-user rejection) to §9 with its
  vectors and remove "pending" in §3 and §10.
- **KOR-33 (context checkpoints):** they carry whatever the session read (§8 point 4, KOR-57 point 6); KOR-33 is the
  place where the checkpoint key is chosen.
- **PRF on real devices:** the procedure [manual-checks/prf-devices.md](manual-checks/prf-devices.md) is open; until it
  is done, KM-02 is verified with virtual authenticators only.

### AUTH-03 – Methods in the data model

KM-44: the hub stores methods and slots only with a `method_sig` that verifies under the registered identity and with
a fresh proof; a test per kind that a slot write without either is refused; sessions name their method; `last_method`.

### AUTH-04 – Access key

KM-46: registration, sign-in and per-request signing with an access key in the web client and the agent tool; a test
that a slot sealed to another key does not open; the old agent-account registration deprecated.

### AUTH-05 – Password and email handle

KM-45, KM-48, KM-49: OPAQUE endpoints with fake answers and the online limits; a test that a database copy without
the server setup gives no oracle; the handle verification and a route inventory test that no endpoint resets a secret
or opens anything by mail; the strength vectors `strength.json` passed by the web client and the agent tool.

### AUTH-06 – Passkey without PRF

KM-47: the passphrase slot, its unlock and the non-blocking notice; the "PRF required" withdrawal removed (KM-02
replaced); a test with a virtual authenticator without PRF for registration, sign-in, adding and recovery.

### AUTH-07 – No account type

KM-50: every branch on whether an account has a passkey removed; the account of an agent alone converted into an
access key (ADR-563 §15.3); a test that confirming a delegated agent needs a fresh proof of a sign-in method for every
account and is refused for the agent key alone.

### Decisions for the orchestrator

- **D1 – Idea 35 and the device's keys.**
  "Die Zuweisung steuert Rechenkapazität, nicht Datenzugriff" cannot hold for
  the device itself: whatever runs on it is plaintext there (A7, technically required).
  Proposed interpretation for
  part C: the assignment gives no **person** access to data; the assigned device holds the keys of what it serves, and
  the assignment dialog says so.
- **D2 – Revoking an invitation whose package was looked up.**
  The package carries the current `OK` and `WK` of the
  invited and default workgroups.
  The hub knows whether a lookup happened.
  Options: (a) accept as residual risk (code
  leaks are rare; the accept is visible), (b) a revocation after a lookup triggers the rotation of those scopes in the
  same batch.
  Recommended: (b) as a small Spur-K item.
- **D3 – Read release per task for KOR-45 (way B of §8 point 3).**
  Wanted, or is way A (assignment) enough?
  Recommended: way A now; way B only if a real case needs a session to read a workgroup its device must not serve.

## 12. Order of the cryptography packages

Current dependencies → proposed:

- Package: KOR-55
  - Current dependencies: KOR-54, KOR-49, KOR-41, KOR-42
  - Proposed: unchanged
- Package: KOR-57
  - Current dependencies: KOR-55, KOR-42, KOR-33
  - Proposed: unchanged; the rekey (point 5) becomes part of the package, not optional
- Package: KOR-56
  - Current dependencies: KOR-57, KOR-26
  - Proposed: unchanged
- Package: KOR-45
  - Current dependencies: KOR-46, KOR-49, KOR-39, KOR-41, KOR-35, KOR-54, KOR-60
  - Proposed: unchanged; its acceptance test "session in WG A reads WG B" needs a device assigned to both (KOR-41) under way A
- Package: KOR-47
  - Current dependencies: KOR-25, KOR-42
  - Proposed: **add KOR-54 and KOR-55**: the org credential scope is Spur-K work in the same verifier files; or split the scope into its own Spur-K item before KOR-47
- Package: KOR-58
  - Current dependencies: KOR-46, KOR-41, KOR-43
  - Proposed: unchanged; note the key requirement above
