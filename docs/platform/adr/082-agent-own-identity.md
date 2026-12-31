# ADR-082: The main orchestrator's own identity, real revocation and the orchestrator on platform hardware

Status: Accepted (2026-11-24, KOR-57; refined after the design review, §9 takes precedence). §3 and the replacement
of a previous agent in §1, §2 and §4 superseded by [ADR-432](432-any-number-of-orchestrators.md) (2026-12-02).
Supersedes ADR-056 §2 (key handover of the user's identity) and §9 (design of
the orchestrator on platform hardware) and amends ADR-056 §4a, §5, ADR-067 and ADR-071 where named.
Implements concept
idea 34 ("eigene kryptografische Session-/Geräteidentität ähnlich SSH-Schlüsseln … Widerruf … Der Orchestrator kann
auf DFX-Hardware oder lokal laufen"), the open part of idea 30 ("Rechtevererbung, Schlüsselverteilung und Widerruf")
for the agent, and closes the "later hardening" of interpretation A3.
Respects E-03, E-04, E-11, E-19, E-25, E-27.
Key model: `key-model.md` §11 "KOR-57" (rules KM-28, KM-29, KM-30, KM-37). §7 and §9.10 superseded by ADR-563
§10.2 and §15.3 (rule E-55, 2026-12-04; built by AUTH-07): the registering agent of an account alone becomes the holder
of an access key, a sign-in method of the account, not an agent; the old confirmation form is refused for every
account, whatever its methods. §9.14 (company GitHub accounts) amended by
[ADR-681](681-github-app-company-identity.md) (2026-12-05): a GitHub App record is reconnected with its App ID and key.
§9.14 (the tool's `credentials.read_record`) amended by [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)
§3: for the kind `telegram_bot` it also admits a device entitled to the owner's `CK` as author.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): sections 6.4, 7 and 8 are superseded where they keep a step for the person against their own agent with full access, and so is the demand of section 9.1 that the person confirms an organization; the protections of section 9 against a revoked or replaced agent stay.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, A1, A3 and A9).

- [KONZEPT](../KONZEPT.md): [Idee 30](../KONZEPT.md#k-idee-30), [Idee 34](../KONZEPT.md#k-idee-34), [A3](../KONZEPT.md#a-3), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: The main orchestrator has its own identity as a sub-principal of its user in every membership log (delegation certificate with generation), real revocation by rotation, conversion of earlier agents, and the orchestrator as a platform session

## Context
- Since ADR-056 a paired agent receives the **user's identity bundle** (sealed to its key and to the handover secret
  `r`).
  Revocation refuses its key at the hub and deletes the sealed copy there (a secret, never kept; the agent row's
  other columns stay in `hub.row_history`, rule [E-66](../KONZEPT.md#e-66)), but the agent's own copy keeps
  opening every wrap made to the user, also future ones (from a copy of the hub's data or through a hub that colludes),
  and it can sign entries, events and wraps as the user.
  Identities never rotate.
- The verifiers (hub reference `agent_hub.log`, the runner's checked copy `agent_runner.crypto.log`, web
  `web/src/core/log`) know two principal kinds in a membership log: users and devices.
  Entitlement to a scope epoch is
  one function of the verified state (`OrgState.can_read` → `readers`), used by W2, catch-up, the rotation set R and
  the batch rule "every reader of a new epoch has a wrap".
- An agent must stay able to do everything its user can do (E-04), without a person for each step (E-03, E-26), and
  an account of an agent alone (E-27, ADR-071) keeps working without any person.
- KOR-55 (trust anchor of the runner) is deferred by the owner (E-25).
  This ADR builds on today's trust of the runner
  in the hub; the places where KOR-55 would add something are listed in the report of KOR-57.

## Decision

### 1. The agent is a sub-principal of its user in every membership log of the user
- The agent's existing key pair (X25519 `kem` + Ed25519 `sig`, drawn by the agent tool, ADR-056 §1) **is** its
  identity.
  It never receives the user's identity any more (accounts of persons).
- **Delegation certificate.**
  At the confirmation (the passkey gesture) the user's browser signs once
  `cert = Ed25519_user(P‖"agent-cert\0"‖canonical({"agent":agent_id,"pub":{kem,sig},"user":user_id}))`.
  It is the user's signature that makes the key an agent of the user; every verifier checks it under the user's
  signing key from its verified log.
  The hub keeps it in the agent row (public, not secret).
- **New entry type `agent_add`** `{subject: agent_id, user: user_id, pub{kem,sig}, cert}` (plus the common fields).
  `by` is the user (signed with the user's identity) or the agent itself (`by == subject`, signed with the agent's
  key from `pub`).
  L5 (`log_agent` on failure): `user` is an active user member; `cert` valid under the user's key in
  the state before the entry; `subject` was never a principal of this org (an agent ID never comes back) and is not a
  user or device ID; the user has **no active agent** in this org (exactly one, §3).
  Nobody else may append it: an
  agent cannot add another agent (it has no certificate for a key other than its own, and only the user's identity
  signs certificates), and a hub cannot insert a sub-principal (it holds no user identity).
- **Optional `agent` member in `genesis` and `accept`** (user invitations): `{id, pub{kem,sig}, cert}`.
  Then `sig` of
  the entry is made by the agent's key (and `inv_sig` as before); the entry also adds the agent (with the same L5
  rule).
  This lets the agent create an organization or accept an invitation for its user without the user's private
  key (E-03); `subject`/`pub` stay the user's and are checked as before.
- **State.**
  `Principal(kind="agent", role="agent", parent=user)`.
  One resolution function `acting(p)` (the parent of
  an agent, else `p`) is used by every right: an agent is active while it is not removed **and** its parent is an
  active member; `remove` of a user removes its agent at the same `seq` (no dormant agent, §9.2); `is_admin`,
  `explicit_access`, `wg_access`, `inherited`, `can_write_wg`, `can_read` of an agent are those of its parent.
  An agent never has a role, explicit access or
  assignments of its own: `grant`, `ungrant`, `role`, `admit`, `invite` subjects and `member.name` targets stay users.
- **Entitlement ("the active agent of U receives what U receives").**
  Because `can_read` resolves through `acting`,
  the agent is in `readers(scope)` exactly when its user is: W2, catch-up, R and the batch rule need no second rule.
  `cred_readers(owner)` (credential key) adds the owner's active agents in every org the owner is an active member of.
  The agent is never a reader of anything its user does not read (not of a future support release either, which is a
  separate principal).
- **Authoring.**
  An active agent authors entries, events, wraps and credential records under its own ID with its own
  key and the rights of its user: L4 checks its `sig` key, L5/E5 check `acting(by)`; for "self" rules (`remove` with
  `subject == by` = leaving, `role` self-demotion, `member.profile` `ref == author`) the comparison uses `acting`.
  E3 treats an agent as a user.
  Readers show the author as "Agent of <user>".
- **Hub attribution.**
  A request of an agent with its own identity is authorised as its user (scope, routes and
  rights unchanged, ADR-056 §4) but its **cryptographic actor** is the agent: log entries must have `by` = the agent
  (or the user, when the agent still signs with the user's identity during conversion, §5), events `author`, wraps
  `wrapped_by` and credential records `author` = the agent; the hub checks them with the agent's key from the
  verified log (credential records: from the agent row's certificate, checked under the user's registered key).
- **Community** (E-20): an agent with its own identity is a community author of its own ("Agent of <user>"): it asks
  for the community key with its own key like any member and signs its messages with its own key; the hub serves its
  public keys from the agent row (with the certificate) where it serves a user's identity today.
  A mute of its user
  binds it, a mute named through it binds its user and the user's other agents, and it shares its user's community
  rate limits: an agent is never more than its user.
- **What needs the user's identity itself** stays with the user's clients: a new recovery code (it seals the
  identity) – the agent tool opens the settings page in the user's browser, as it does for adding a passkey
  (ADR-056 §4); the parity table says so.
- **Device requests** of an agent carry the agent's ID in `header.user` and are signed by the agent; the device takes
  the owner (whose `CK`, whose connection) as `acting(user)` and encrypts the response to the agent's `kem` from the
  log.
  HOT-14 ("acting user" = author of the prompt) maps an agent author to its user.

### 2. Pairing hands over no identity
- `POST /v1/me/agents` (confirmation) takes instead of `bundle_ct`: `cert` and `batches` – one append batch per
  organization of the user (`{org, expected_seq, entries, wraps}`), containing (a) when the user's previous main
  orchestrator is in that log: `remove{subject: previous}` + one `rotate` per element of R + the wraps of the new
  epochs for every remaining reader, then (b) `agent_add{by: user}` + wraps of every epoch the browser holds of every
  scope the user reads, to the new agent – and `cred_wraps`: every epoch of the user's `CK` the browser holds, wrapped
  to the agent.
  The hub refuses an entry that `POST /v1/orgs/{org}/log` refuses (`invite`, `invite_revoke`, a device
  `accept`; `400 request_invalid` at `/batches/{i}/entries/{j}`, HUB-05), checks every batch with the ordinary batch
  rules (`check_batch`, W3 with `wrapped_by` = the user) and stores the confirmation, the replacement and all batches in **one transaction**: either the new agent is
  in every log with its keys and the previous one is out of every log with its scopes rotated, or nothing changed.
- **The agent's anchor: its user's public keys, bound to `r`.**
  Instead of the identity the browser seals the user's
  **public** identity keys and the certificate the same way the identity was sealed (`k` from `r`, HPKE to the
  agent's key; new label `agent-user\0`, plaintext `canonical({"cert","kem","sig"})`, stored in `bundle_ct`'s place as
  `user_ct`).
  A hub that does not know `r` can neither swap the user nor hand the agent an account of its choosing;
  the agent verifies every log against these keys (its user's `genesis`/`accept`/`admit` and its own `agent_add` with
  that certificate), as it verified them against the identity before.
- The handover over the loopback (or, remote, sealed by ADR-067) still carries `r`.
  After the claim the agent reads
  its own wraps (`recipient = agent_id`) through the ordinary endpoints.
- An old web tab that still sends `bundle_ct` is accepted (the old form, ADR-056); the agent tool then converts the
  agent at once (§5), so the copy is short-lived and the hub keeps no sealed identity afterwards.
- `credential.json`-style formats, events and wraps are unchanged: only the author and recipient IDs are new values.

### 3. Exactly one, also in the logs
> **Superseded by [ADR-432](432-any-number-of-orchestrators.md) (2026-12-02):** a user has any number of agents, at
> the hub and in every log; a new one is added `alongside` and replaces none.
> The text below describes entries
> written without `alongside`, which keep their meaning.

- At the hub: unchanged (`agent_one_per_user`, confirmations of one user serialised); a pairing of a platform session
  (§6) is a pairing like any other, so "exactly one" holds over local and platform form.
- In every log: at most one active agent per user (L5 of `agent_add`).
  A replacement is `remove` of the old one
  before `agent_add` of the new one in the same batch.

### 4. Real revocation
- **What revocation does.**
  The hub refuses the key at once (as before).
  In every log in which the agent is active,
  `remove{subject: agent}` puts every org and workgroup scope it read into R (= everything its user reads), and the
  batch must rotate all of them and wrap the new epochs for every remaining reader (existing rule).
  The user's `CK`
  is never in R (KM-20): the user's client rotates `CK` in the same flow as a separate step and re-encrypts the
  user's credential records.
  After that, nothing new is wrapped to the agent's key: its copy of the hub's data opens
  only what it could open before.
- **Who removes.**
  `remove{subject: agent}` may be appended by the agent itself (it leaves: R becomes `pending` and is
  rotated in the background by its user's clients or the admins, as for a member that leaves), by its user, by another
  active agent of the same user (the new orchestrator cleans up after the old one) or by an admin.
  Every client of
  the user (browser, active agent tool) runs the same background job: a revoked agent of the user still active in a
  log is removed with its R; a pending rotation is done (existing job).
- **The revocation dialog** says honestly what the agent keeps: everything it has already read, and – for an agent
  paired before this change that held a copy of the user's identity – that this copy keeps opening what is
  encrypted for the user (§5).
- Revocations: "Disconnect" in the settings and `agents revoke` (both the hub row and the log removal), the
  replacement by a new pairing (in the confirmation batches, §2), the end of an orchestrator session (§6.5), the
  recovery to a new agent of an account without a passkey (ADR-071 §3).

### 5. Agents paired before: converted without anyone doing anything
- The hub marks an agent row that still holds a sealed identity of an account **with a passkey** as `migrate` in
  `GET /v1/agent/me`.
  On its next command the agent tool converts itself: it signs the certificate with the user's
  identity it still holds (that identity reached it through the user's passkey-confirmed pairing, so the signature is
  the user's), builds per organization `agent_add{by: user}` + wraps of every epoch it holds to its own key, and the
  `CK` wraps, and sends them with `POST /v1/agent/identity`; the hub stores all batches, the certificate and
  `own_identity` in one transaction and deletes the sealed identity (never kept; the changed columns stay in
  `hub.row_history`, E-66).
  The tool then deletes the user's identity from
  its state.
  From then on it works exactly like a newly paired agent.
- **Residual risk (stated in the settings and the revocation dialog):** a copy of the user's identity that an agent
  made before the conversion keeps opening what is wrapped to the user.
  Closing this needs the rotation of the user's
  identity (below), which is not built.
- **Rotation of the user's identity (`rekey`) – evaluated, not built (E-25).**
  It needs a new log entry signed by the
  old and the new key, R = every scope of every org of the user, the hub's registered identity and the platform
  anchors (`user_certify`, ADR-060) renewed, the recovery slot replaced by a new code and every passkey slot resealed –
  which needs the PRF output of **every** passkey (one gesture per passkey, or the other passkeys lose the unlock) –
  plus re-pinning in the community.
  That is not small; it is a separate package if the owner orders it (also the
  answer to a lost unlocked device or remembered browser, `key-model.md` §5).

### 6. The main orchestrator on platform hardware
1. **Request.**
   On the page of a running main session of the user (the user is the task owner) the user chooses
   "Make this session my main orchestrator".
   The web client sends `POST /v1/sessions/{id}/orchestrator` (browser
   session of the task owner; an agent may not ask for it: it is a step of the person, §6.4).
   The hub records the
   request and hints the session's runner.
2. **Keys in the VM.**
   The runner asks the guest (control op `orchestrator.keys`) to start the agent tool inside the
   VM (`agent-platform pair --session`): it draws the key pair there and keeps the private part only in the VM
   (`$AGENT_PLATFORM_HOME` in the session's home).
   The guest returns `{pairing_id, pub, pop}`.
   The runner registers
   the pairing (`POST /v1/device/orchestrator-pairings`, signed by the device: the hub binds it to that session, its
   device and its task owner) together with `device_sig = Ed25519_device(P‖"orchestrator-key\0"‖canonical({"fp",
   "pairing_id","session"}))`.
3. **Approval.**
   The page shows the session, its device and "replaces <name>", checks `device_sig` under the device's
   key from the verified log (platform device: the platform log) and the keys of the pairing against `fp`, and runs
   the login ceremony tagged with the pairing; then it confirms exactly as §2 (same replacement, same batches) and
   seals the handover `{k, r}` to the session's key in the remote format of ADR-067
   (`P‖"agent-handover\0"‖ids`).
   The hub relays it; the tool in the VM claims as a remote agent does.
4. **Gesture only from the person.**
   `POST /v1/sessions/{id}/orchestrator` and the confirmation are refused for any
   principal other than the browser session of the task owner (the confirmation needs the pairing-tagged login, as
   every pairing).
   A session cannot make itself the orchestrator: it has no browser session, and the runner can only
   register keys, never confirm them.
5. **Channel and tools.**
   The tool in the VM reaches the hub only **through the runner**: it signs every request with
   its key and hands it to the guest (`POST /v1/hub-relay` on the session's local API); the runner forwards it
   unchanged to the hub and returns the hub's signed answer, which the tool verifies with its pinned hub key.
   The
   runner relays only for a session that has an orchestrator pairing and only to the hub.
   Claude Code in that session
   gets the tool's local MCP server (`agent-platform mcp`, KOR-63) as an additional MCP server: these are the
   platform tools of the orchestrator – every call is a signed hub request with the hub's checks and audit
   ("controlled operations").
   Nothing else changes for the session (no execution right, the sandbox stays).
6. **End.**
   When the session ends (any end state, VM reset, device unassignment), the hub revokes the orchestrator
   agent at once (reason `session_ended`); the log removal follows by the user's clients (§4).
   The keys never leave
   the VM and do not outlive it.
   The orchestrator session writes **no context checkpoint** (KOR-33): it reads every
   scope of its user, and a checkpoint sealed under its workgroup's key would show that to every reader of the
   workgroup (`key-model.md` §11 KOR-57 point 6).
   Billing as for every session (KOR-31).
7. **Audit.**
   Every request of the orchestrator is an agent request: actor "Agent of <user>", `agent_id` set, as for a
   local agent; the agent list shows where it runs (`session`).

### 7. Accounts of an agent alone (E-27, ADR-071)
Unchanged: the registering agent holds the account's identity because it **is** the account's only holder; there is no
person whose identity could be protected from it.
A pairing confirmed by such an agent (`agents confirm`) builds the
same certificate and batches as a browser (§2), so the new agent is a sub-principal.
Recovery to a new agent keeps
ADR-071 §3; the recovering agent then holds the identity again.

### 8. Threat model (additions to `04-crypto.md` §9 and `11-agent-access.md` §9)
- Attacker: Active hub inserts a sub-principal
  - Protection: `cert` under the user's key from the verified log; `agent_add` by user or by the certified agent only
  - Residual risk: –
- Attacker: Agent pairs another agent
  - Protection: certificates only from the user's identity; confirmation only from the pairing-tagged passkey login
  - Residual risk: an account without a passkey (E-27) confirms by its agent by design
- Attacker: Revoked agent with a copy of the hub's data
  - Protection: atomic `remove` + R in every log, `CK` rotation; hub refuses the key
  - Residual risk: what it read before; with a colluding hub it can add itself to an org its user joins **later** (certificates are not time-bound; the user's clients remove it from every log they see, and the hub refuses its key)
- Attacker: Agent paired before this change
  - Protection: conversion deletes the hub's and the tool's copy
  - Residual risk: a copy made earlier keeps opening wraps to the user (no `rekey`, §5)
- Attacker: Session makes itself the orchestrator
  - Protection: request and confirmation only by the task owner's passkey-tagged browser session
  - Residual risk: –
- Attacker: Runner or device of the orchestrator session
  - Protection: `device_sig` over `fp`; dialog names session and device; requests signed in the VM, answers signed by the hub
  - Residual risk: the device sees the VM at run time (it executes the session; accepted as for any session); it can withhold or delay (denial)
- Attacker: Hub serves another session key
  - Protection: `device_sig` of the session's device
  - Residual risk: (KOR-55 not built: the runner trusts the hub's session binding)

## Consequences
- New log entry type and optional members: all three verifiers and the vectors change together (`log.json`,
  `log-wraps.json`, `log-rotation.json`, `log-events.json`, `agent.json`); readers of an older version refuse a log
  with `agent_add` (`log_type`): hub, web build and runner must be released before an agent with its own identity
  exists.
  Order: hub + web (one release), runners, golden image (agent tool in the guest), then the agent tool.
- Migration (hub): agent row columns `own_identity`, `cert`, `session_id`, `revoked_reason` (additive).
- The agent tool keeps two modes: own identity (every agent of a person) and the account's identity (the registering
  agent of an account alone).
- Rejected: a shared "agent scope" key (one more key to rotate, same trust); a per-user agent log (a second log kind
  in every verifier, while the org logs are where rights live); time-bound certificates (a renewal step for nothing a
  rotation does not already give); the rotation of the user's identity (§5).

## 9. Refinements after the design review (binding; they take precedence over §1–§8)

1. **Generation.**
   The certificate text is `P‖"agent-cert\0"‖canonical({"agent","gen","pub","user","v":1})` with
   `gen` ≥ 1, one more than the highest generation the hub has issued for the user (the hub counts, the browser signs
   it).
   In a log, `agent_add` (and the `agent` member) needs `gen` greater than every generation of an agent of the
   same user in that log – except the same agent ID coming back after its user rejoined (`gen` equal to its own).
   An
   `agent_add` whose user has an active agent with a lower generation **replaces** it: the old agent is removed at
   the same `seq` and its R is owed in the same batch (so a new orchestrator that is not yet in a log cleans up there
   itself).
   Across logs, one pure function of the verified states, `revoked_agents(states)`, names every agent that is
   superseded (a higher generation of its user exists in any log) or was removed other than together with its user
   in any log; such an agent is no credential reader (`cred_readers`), the user's clients remove it from every log
   where it is still active, and a log whose only proof of the user (`genesis`/`accept`) was signed by such an agent
   is not trusted by the user's clients and gives no consent (no device of that org becomes a credential reader).
   *Amendment (2026-12-02): the person's explicit confirmation of an organization.*
   Revoking an agent - a
   replacement by a re-pairing as well as a Disconnect - also ends the consent of every organization that agent joined
   for its user (the agent signed the user's `genesis`/`accept`): their devices are no credential readers of the user
   any more, and the user's own GitHub connection stops reaching a task device of such an organization that is in no
   other organization of the user (E-50).
   The user gets such an organization back **only through an explicit,
   user-signed confirmation of that organization**: the log entry `trust {subject}` (§4.7 of `04-crypto.md`), signed by
   the user or by the user's current agent under the certificate the user signed (`acting(by) == subject`, `subject`
   an active user member), adds its signer to the user's `anchors` (each signer once; after the user's own
   confirmation nothing changes any more); the consent of a membership whose join agent is revoked is then judged by
   those anchors - any of them that is the user, or an agent that is not revoked (`wraps.anchored`; with several
   agents of ADR-432 the confirmation of each signer counts on its own).
   A client writes it only after
   the person confirmed that organization by name: in the web app under Settings → Connected agents → "Organizations
   to confirm" (`core/org/trust.ts`; the list and the dialog name the organization by its verified name, and "Confirm"
   stays disabled while that name is not known), in the agent tool with
   `agent-platform org catch-up --org <org_id> --trust "<org name>"`, which refuses unless the name is the
   organization's exact verified name (`org_name_mismatch`), so an agent cannot confirm without the person having named
   the organization (`status` lists the organizations that wait, `wraps.unconfirmed`, and the upkeep names them before
   every writing command, `unconfirmed_orgs`, each with the question the agent must ask the person first).
   Until then
   the organization stays out of `cred_readers`; after it, the catch-up wraps the user's current `CK` to its devices, so
   no credential rotation is needed.
   Nothing confirms by itself: the agent's own `agent_add` (the tool's self-add), the
   `agent_add` batch of a re-pairing and the clean-up that removes a revoked agent from the logs never set an anchor.
   An anchor whose signer is revoked later (the confirming agent is superseded too) gives no consent any more; the
   user's own confirmation stays: a later `trust` changes nothing then, so an agent that is superseded elsewhere but
   still active in that log cannot withdraw it (its own anchor would give no consent anyway).
   No other principal can
   confirm for the user: another member, an admin, a device, an agent of another user, a removed agent
   (`log_rights`).
   The clean-up's removal of a superseded agent never
   blocks a later confirmation: the anchor is judged independently of how the join agent was revoked.
   A membership the
   user joined by its own key needs no confirmation, and a user admitted without its own join (ADR-060) cannot
   consent this way - it joins again with its own invitation.
   The hub accepts `trust` only while every active device of
   the organization announced `log.trust` (`409 peer_outdated`, as for `log.support`).
   A certified platform device can
   also receive the key through the platform key (ADR-470), but only once a certified platform device that is a
   credential reader of the user has sealed it for the platform key (target of ADR-538, rule E-62, steps P5 and P6:
   among platform devices only the central executors receive it, through the central platform key).
   When a device can receive the key in neither way, `github.request_connection` and an operation that needs the user's own connection answer `identity_unavailable` at
   once and name this confirmation (command and web path) as the repair (`identity.NOT_READER`).

   *Rejected: automatic re-anchoring.*
   A first fix let any later `agent_add` of the user in that log anchor the
   membership anew, so a re-pairing kept those organizations consenting by itself.
   The review of that design showed
   the attack it reopens: a compromised agent joins an organization the user never wanted (it can sign the user's
   `accept` of an invitation it obtained); the user notices and revokes or replaces the agent, which ends that
   consent - and the successor's automatic self-add or the mandatory `agent_add` batch of the next re-pairing would
   re-trust exactly that organization without the person ever looking at it, handing the user's credential key to its
   devices again.
   Both steps are automatic and no decision of the person about that organization, so neither may
   restore consent; only the person's confirmation of the organization by name does.
2. **No dormancy.**
   `remove` of a user removes its active agent at the same `seq` ("with its user").
   The same agent
   may come back when the user rejoins (`agent` member of `accept`, or `agent_add` with its own generation), never an
   agent that was removed otherwise.
3. **`acting` applies to `by` only**, never to `subject`.
   `remove{subject: agent}` by anyone but the agent itself owes
   R in the batch; by the agent itself it is pending.
   `remove{subject: user}` by its own agent is the user leaving
   (pending).
4. **Inheritance of every slot.**
   Catch-up and W2 follow one rule: every wrap slot its user is entitled to (every
   epoch, also older ones delivered on request or after a promotion) is a slot of the user's active agent.
   Holders
   wrap all epochs they hold for the agent; `explicit_access`/`inherited` resolve through `acting`.
5. **`CK` in every revocation.**
   Every revocation and replacement ends with the rotation of the user's `CK` and the
   re-encryption of the user's credential records by the user's client – browser **or** the active agent tool (E-04) –
   after the removal from the logs; records an old agent authored are thereby re-signed (under an epoch within the
   bound of §9.15; one above it is deleted).
   Readers accept a credential
   record authored by an agent that is the owner's active, not revoked agent in the verified logs.
6. **Orchestrator session only in the user's private organization and only on platform devices.**
   Its workgroup's
   readers are then only the user, the user's agent and the executing devices, so the session's events (prompts,
   output, tool results) do not show the user's other organizations to anybody else, and only the user (or its agent)
   can prompt it (idea 36 does not apply in a private organization).
   The dialog and the hub refuse every other case.
7. **The key in the VM.**
   The guest starts the orchestrator's agent tool under its own system account (not the
   session's), with its state directory `0700` of that account; Claude Code reaches its MCP server through a socket
   that the guest offers to that session only.
   Claude Code can neither read the key nor start the tool.
   This is a
   stated exception to KM-37 (the tool and its cryptography library are in the guest image, used only by that
   account); the session itself still holds no key and executes nothing new.
8. **Signed handover.**
   The browser signs the sealed handover with the user's identity
   (`P‖"orchestrator-handover\0"‖canonical({"ct","pairing","session"})`); the runner checks the signature under the
   task owner's key from its verified log before it passes the ciphertext and the user's public keys into the VM.
   A
   hub cannot hand the session an account of its choosing.
   (The binding of the session to its task owner is the
   hub's; one of the places KOR-55 would anchor.)
9. **"Ruht" is a revocation.**
   Idea 34 says the delegation rests at the session's end; since no key outlives the VM,
   resting and revocation are the same: the hub revokes, the user's clients remove it with R. A new orchestrator needs
   a new gesture.
10. **The old form ends.**
    The hub refuses the old confirmation form with `bundle_ct` for an account with a passkey
    (`409 client_outdated`); an old tab reloads.
    Agents still holding the identity convert on their next command;
    agents of an account alone that later gets a passkey are converted the same way.
11. **Rekey** stays unbuilt (§5) and is reported to the owner as a decision: without it a copy of the identity that
    an agent made before its conversion keeps its reach.
    The key model states this residual for KM-30.
12. Device-request follow-ups compare requesters through `acting`; the community accepts an agent's messages only
    while it is its user's active agent at the hub (residual: a colluding hub).
    Confirmations retry a batch on
    `seq_conflict` with a fresh head.
13. **As built (KOR-57 stage b).** §6.2 and §6.5 name the channel of the design; the build differs in place, not in
    substance: the tool runs under the guest's own system account `agent-orch` with its state in `/var/lib/agent-orch`
    (not `$AGENT_PLATFORM_HOME` in the session's home), and it hands its signed hub requests to the guest control
    process over that account's socket `orch.sock` (not `POST /v1/hub-relay` on the session's local API); the runner
    forwards them unchanged (05-runner.md §17).
    The hub also ends the orchestrator when its session is suspended (a
    suspended VM holds no keys) and when the session stops fitting §9.6 while it runs (another user member of the
    private organization, a decertified device), always with `session_ended`.
14. **Further records follow the re-sign; records of a replaced agent are repaired (2026-12-02).**
    Observed: two
    pairings on the same computer within a minute replaced generation 1 by 2 and 2 by 3; one further
    `claude_subscription` record whose newest version generation 1 had written became `unverifiable`
    (`author_not_writer`), every later write of generation 3 was refused, and the web counted the record as usable.
    Cause: the re-sign of §9.5 ran only over the primary records (`GET /v1/me/credentials`, the body of
    `POST /v1/me/credentials/rotate`); further records (`claude_subscription`, `mailbox`, `github`, ADR-078/090/099)
    kept the replaced agent as author (the tool's `identities.rewrap_own` opened them with the reader's rule and
    skipped them), and the readers rightly accept only the owner's active agent.
    The tool's writes open the current
    version first, so they failed locally with `hub_refused` `author_not_writer`; the web took the hub's plaintext state
    of a record it could not open.
    Decided:
    - **Readers stay as §9.5 says.**
      A record is verified when its author is the owner, the owner's active, not
      revoked agent, or a device the verified logs entitle to the owner's `CK` - in the tool now also for
      `credentials list` and `mailbox list`, and in the runner's cache (`credentials/cache.author_key`), which all
      accepted every agent of the user in a verified log, also one the person disconnected.
      The tool's other reads of a
      primary record (`credentials.read_record`: `rules show`, `status`, `diagnose`, the fields a new version keeps)
      accept only the owner, the active agent itself and, since ADR-432, any other active agent of the owner - no
      device, as they never did (for the kind `telegram_bot` the addendum below admits one) - and no longer a former
      agent.
      Nothing is widened for
      an agent that was removed, for a foreign author or for a device that lost eligibility; writes that open the
      current version first (`rename`, `note`, `use`, `logout`, `mailbox change`, `set-mailbox`, ...) stay strict, and
      a primary record whose current version a former agent of the user wrote (replaced or disconnected) is not
      written over (`credentials._put` refuses with `author_not_writer`, so no kept field - name, purpose, release - is
      lost; the rotation re-signs it under §9.5's rule).
    - *Addendum (ADR-706 §3):* `credentials.read_record` admits a device entitled to the owner's `CK` as author for the
      kind `telegram_bot` only - the device that links a Telegram account writes that record's next version; every
      other kind stays as above.
      Its rule (`credentials._reader_key`) names the owner, the active agent and any other
      active agent of the owner that no verified log revokes; the device of `telegram_bot` comes on top of these three.
    - *Addendum ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) §2, 2026-12-22):* a subscription an
      organization owns has no owner identity; its writers are the readers of the organization's own `cred` scope by
      its verified log - its active admins, their agents that this log does not revoke and its devices of KM-35 - each
      with the key that log names, and the hub's verdict (`agent_hub.subscriptions.verdict`) judges such a record by
      them.
    - **The re-signer's rule for further records** (`agent_platform.resign`), used only to re-sign them: an agent A of
      user U is *replaced* when, in a verified log, an `agent_add` (or the `agent` member of `genesis`/`accept`) of a
      higher generation of U removed A at the same `seq` (`verify._add_agent`) and no removal by its owner (a
      revocation: "Disconnect" or `agents revoke` once their clean-up landed, the agent leaving by itself) ended A in
      any log before that; a `remove` adds no agent at its `seq`, a clean-up removal after the replacement (§4) does not
      count against A, and a removal with its user (the user left one org) or by an admin is no revocation.
      The chain
      A → B → … must end at an agent of U that `revoked_agents` does not name, or at one the hub revoked only because
      its orchestrator session ended (`revoked_reason` `session_ended`: the end of a `pair --session` agent is no
      decision of the person about it, while a "Disconnect" is).
      The hub must also list A as revoked for
      being replaced, or because A's own orchestrator session ended before a later pairing replaced it in the logs
      (`GET /v1/me/agents`, `revoked_reason` `replaced` or `session_ended`): a "Disconnect" revokes at the hub first and
      in the logs later, and a clean-up that has not landed must not let a later pairing make A look replaced; the hub
      can only narrow the rule (no answer: nobody).
      The rule is judged only over
      the logs of every org of the user: a log the hub holds back could hide A's revocation, so then nobody counts.
      A
      replaced in several logs counts only when every chain of successors ends so, so the
      order in which the hub lists the orgs never changes the verdict.
      A's history ends at the
      signed `ts` of the earliest entry that replaced A, with the clock margin between two signers (`SKEW`, 300 s, the
      margin `credkey` uses for losses); a record of A signed later is not re-signed.
      The `ts` of a subscription is not compared (amended 2026-12-29): a new version keeps the `ts` of the one it
      replaces when that is later than the own time (11-agent-access.md), so after a clock that ran ahead A's honest
      version names a time after A's end, and the login would be lost.
      Every other condition holds for it unchanged.
      A signs that `ts` itself, so the
      bound only leaves out what an honest A cannot have written (the hub refuses a revoked agent's key); it is no
      barrier against whoever still holds A's key together with a hub that stores what it writes.
      The automatic steps
      (after an owed rotation, `follow_replacements`) and the person's own `credentials rotate` use the same rule for
      every replaced agent, also one a pairing on another computer replaced, so no record of it is left "nicht
      prüfbar" ("never orphan", the owner's decision B of 2026-12-02).
      **Accepted residual risk:** when A's key still
      exists - for example on the computer whose pairing another computer replaced - its holder can write a record as
      A with a signed `ts` before A's replacement, and a hub that colludes stores it; the successor's tool then re-signs
      it as its own.
      For a subscription the `ts` may be any, which adds nothing to that risk: the holder chooses it anyway.
      Neither alone suffices (the hub refuses a revoked agent's key; the bound by `ts` and the chain
      rule hold), and sending the replacement's reason to the hub's security audit is a separate follow-up, not part
      of this addition.
    - **The primary records keep §9.5's rule.**
      The rotation itself re-signs the primary records of every former
      agent of the user (also a revoked one) and drops those of a device that lost eligibility (`credkey._author_key`,
      unchanged): the hub's rotation must carry every primary record, and §9.5 decided to re-sign them rather than to
      delete the credentials a disconnected agent stored.
      This addition does not extend that to further records.
      Section 9.15 later bounds the epochs such a record opens under; a record above that bound is deleted.
    - **The re-sign covers every further record.**
      After each rotation of `CK` the tool re-seals, as the actor and
      under the new epoch (same ID, `version + 1`), every further subscription and mailbox and every further GitHub
      account of the user whose newest version a replaced agent wrote (`credkey.FURTHER`).
      Another client may have
      rotated first (the browser rotates when it confirms the pairing): the checks around every writing command run
      the same steps once for every replaced agent this pairing has not handled yet (`credkey.follow_replacements`,
      `resigned_for` in `state.json`, kept only when every step succeeded).
      A record that does not open that way, or
      is gone, is left alone and stays unverifiable; a refusal of the hub or a concurrent write of a record re-signed
      for a replaced agent fails the step, which runs again, after the step has tried every other record (a
      concurrent write of any other record skips it, as a re-seal after a rotation always did).
    - **Repair of records already affected**: `agent-platform credentials rotate --force` (the owner's client only:
      the hub takes a rotation from the user or the user's active agent); when no rotation happens - not owed, or
      blocked by a primary record it cannot open - the command re-signs the further records all the same, also for an
      agent handled before.
      Records left behind by a replacement before this version (the incident of 2026-12-02
      among them) are re-signed by the next writing command of the updated tool as well (`follow_replacements` runs for
      every replaced agent this pairing has not handled yet); the command does it at once.
      An `unverifiable` `author_not_writer` entry of
      `subscriptions list`, `mailbox list`, `github accounts` and `credentials list` names it as `next` only when it
      repairs that record (`Resigner.hint`: a replaced agent wrote it within its history); a foreign or revoked author
      gets no such step.
      No command of its own: the rotation is the re-sign §9.5 already decided, and it repairs every
      kind at once.
    - **Company GitHub accounts** (owned by an organization, sealed to its devices only) cannot be re-signed by any
      client: no browser and no agent can open them.
      The devices refuse one whose newest version a revoked agent wrote
      (`agent_runner/credentials/identities._author_key`, unchanged), so `github accounts` lists it with `code`
      `author_not_writer` and the reconnect into the same record as `next` (`github connect --org --identity`).
      The
      web never offers it in a choice (a task's account, a workgroup's or the organization's default), and where it
      still acts (a default, or chosen before) the company screen, the workgroup's default and the task's GitHub
      account say "Not verifiable (author_not_writer)" with the admin's reconnect; a default can still be cleared.

      > **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** the `next` of a GitHub App record
      > a revoked agent wrote is `github connect --org <org> --app-id <app_id> --private-key <file> --identity
      > <record>` (`agent_platform/identities._company_author`); `github connect --org <org> --identity <record>`
      > applies only to the operator's account (ADR-078 section 7), because without `--app-id` the command stores
      > nothing but that account (`github_app_refused`, reason `token_company`).
      > The web reconnects no company account
      > (06-web.md section 8.1): for an App record the company screen shows that agent-tool command instead of a
      > reconnect.
    - **Unverifiable is never usable.**
      The web keeps nothing of the hub's plaintext for a record that does not verify
      (no state, no need; one it only cannot load now - the hub, its own keys or a log does not answer - is no verdict: it keeps its reading
      and the hub's need, but what the hub says about its use counts nowhere until it opens): it is "nicht prüfbar" with its code and why, in no count of the provider ("jetzt nutzbar", the
      mean, the next release; counted apart), and the tool lists it without name or use.
      Further mailboxes and GitHub
      accounts that do not open say "nicht prüfbar" with the error catalog's text of the code the same way.
      The runner refuses such a
      record before it caches it (`credentials/cache.author_key`), so no session is offered it and no device re-seals
      it; a shared subscription already in the operator pool has its author checked again at every refresh, also
      when its version did not change, and leaves the pool once its author is no writer any more
      (`model/operator._shared_entry`); a mailbox that does not open is read for no session either.
    - **No silent replacement by the tool.**
      `pair`, `register` (also `--remote`), `register --own-account` (unless it
      resumes its own unfinished registration) and `recover` on a computer that holds a pairing (a `state.json`, also a
      damaged one) refuse with `already_paired` unless `--replace --reason <text>` is given; the reason opens the
      pairing's message where a page confirms it.
      Right before the new state is stored (`Home.replace_state`), a line
      with the replaced agent (null for a damaged state), the new agent and the reason goes into `replacements.jsonl`
      of the state directory first, which a new pairing never deletes, and only then are the old keys deleted.
      A
      pairing started without `--replace` can still find a pairing stored here then - another one completed while it
      waited for its confirmation (a parallel `pair` or `register`, or `pair --remote` before `--wait`).
      By then the
      person has confirmed it and the hub has replaced the stored agent, so refusing would leave only a revoked agent
      here: it is stored, and the line names that it replaced one stored meanwhile (`state.PARALLEL_REASON`).
      A
      command that meets `key_revoked` (the hub revokes the stored agent when the person confirms a new pairing,
      before that pairing stores its state, and on a Disconnect) journals the deletion of the revoked state first
      (`Home.revoked_state`), with no new agent and a fixed reason: a pending pairing may never be confirmed; so does
      `agents revoke` of the stored agent itself, with its own fixed reason (`state.SELF_REVOKED_REASON`).
      The
      pairing that then stores its state here with a reason (`pair --remote --replace --reason` at `--wait`, or a
      loopback pairing) journals itself and that reason, once, naming the revoked agent of that line - only when that
      agent was the one stored here when the pairing started (`Pairing.replacing`, kept in `pending.json`); any other
      pairing that finds nothing paired (a first one, one of a session, one started after the agent went) journals
      nothing, since it replaced nobody here.
      So neither the
      line nor the reason is lost, and no successor is journaled that never completed.
      The journal records what happened
      on this computer; what is re-signed follows the logs and the hub alone (the rule above), so a Disconnect
      journaled here re-signs nothing.
      `replacements.jsonl` is checked like every file of the state directory (`0600`, owned by the user, no
      symlink: `state_damaged` otherwise), and before every step at the hub that cannot be undone - the start of
      `pair`, `register` and `recover`, the claim of `pair --wait` and of a session's handover, `agents confirm`,
      `agents revoke` of the agent itself - so no pairing or revocation goes through and then fails to store or delete
      its state for the line it owes.
      `agents confirm` (an account of an agent alone hands itself to a remote pairing with link and code: the
      replacement on purpose) and a session pairing (`pair --session`, confirmed on the session's page) journal their
      replacement with a fixed reason.

      > **Under [ADR-432](432-any-number-of-orchestrators.md):** a confirmed pairing revokes no agent at the hub, so a
      > replacement above is one of this computer's state only: the agent stored here loses its state and keys here
      > and stays connected until it is revoked (settings, `agents revoke`).
      > `agents confirm` adds a further agent,
      > keeps its own state and journals nothing.
      > `key_revoked` follows a Disconnect, `agents revoke` or a recovery.
    - **Not changed here:** the web's own rotation (job 5) still re-seals only the primary records and the further
      GitHub accounts it can open with the reader's rule; the agent tool's step above follows it.
15. **A former agent never introduces a `CK` epoch (2026-12-04).**
    A wrap of the user's `CK` that only a former agent
    of the user made (removed or superseded since) carries no signed time, so nothing tells an epoch that agent created
    while it was active from one made later with its key; the rotation of §9.5 would then open a record under such an
    epoch and re-sign it as the user or the active agent.
    Decided, for the agent tool and the web client (the runner
    is not changed here):
    - **The bound.**
      The agent tool (`Account.cred_epochs`) and the web client (`listOwnKeys`, which `credentialKey`
      reuses) take a former agent's wrap only for an epoch not above the newest epoch that, among the wraps each of
      them reads, the user, the actor or an active agent of the user (the tool: wraps to the actor) or the user or its
      active agent (the web: the user's self-wraps) wrapped; an epoch above it opens nothing (`CredEpochs.beyond`,
      `beyond`).
      The tool takes the split once per rotation (`cred_split`).
      An agent revoked in a verified log it holds
      is a former agent; it judges the bound only while it holds the verified log of every org of the user, else every
      epoch above the bound is `unjudged` (a missing log may name an active agent whose newer epoch raises the bound):
      it opens nothing, and the tool's rotation waits while there is one (`cred_epoch_unjudged`; nothing is deleted,
      re-signed or sealed under a new epoch that would raise the bound above it).
      The web client deletes a record
      under a `beyond` epoch, and builds on a current epoch only an agent of the user wrapped above the user's own
      newest one (`userEpoch`), only while the log of every org of the user is verified and not blocked
      (`logsIncomplete`); else its rotation waits for a later run, and no record is sealed under that epoch
      (`sealingKey`: `epoch_stale`).
      The key of an epoch
      within the bound comes from its most trusted wrap: the user's or the actor's (the web: the user's or its active
      agent's), else an active agent's, else a former agent's. An epoch only a former agent wrapped is never the
      current one and makes no rotation owed by itself (the tool's trigger "the newest epoch only another agent
      wrapped" now covers only an active agent's epoch within the bound; the web takes its current epoch only from
      `keys`).
      A later own epoch - of either client's rotation - raises the bound above such an epoch, and it opens
      again for what is still sealed under it.
      The tool re-signs a record of a replaced agent (the rotation's further
      steps and `follow_replacements`, §9.14) only under an epoch the user, the actor or an active agent of the user
      wrapped to the actor (`Account.vouched_epochs`, judged over the log of every org of the user), so never under
      one only a former agent wrapped, whichever client rotated first; nothing about such an epoch is kept on one
      computer.
    - **The rotation.**
      It re-signs, as §9.5 decided, the records of a former agent under an epoch within the bound.
      A
      record under an epoch above the bound opens for no reader: the rotation deletes it, like the record of a device
      that lost eligibility (the hub takes a rotation only with every primary record), and names it under `dropped`
      (the tool) or counts it in `dropped` (the web).
      It is never re-signed.
      The new epoch follows the newest one
      listed, so the hub's next epoch still matches.
    - **The cost, accepted.**
      An agent that rotated `CK` while it was active (after a loss) and was then replaced or
      disconnected before the user's client rotated again leaves its epoch above the user's newest one: every primary
      record under it - also one the user wrote - is deleted by the next rotation, and a further record under it stays
      "nicht prüfbar" (§9.14).
      Before that rotation the readers already show such a record as unreadable
      (`epoch_stale`).
      The person enters that credential again.
      This includes the common path in which the person
      pairs a new agent before the browser rotated after its old agent's rotation: the browser's rotation the
      replacement owes deletes the primary records under the old agent's epoch.
      The two clients read different wraps
      (the browser only the user's self-wraps, the tool its own wraps, among them the user's wrap of every epoch the
      browser took at the pairing), so the new agent's tool still opens that epoch and, when it rotates first,
      re-signs those records; whichever client rotates first decides.
      Neither re-signs a record under an epoch it
      does not open.
    - **The residual of §9.14 stays.**
      A holder of a former agent's key together with a hub that stores what it writes
      can still write a record as that agent under an epoch within the bound with a signed `ts` of its choice; the
      bound and the re-signer's epoch rule only close the path through a new epoch.
