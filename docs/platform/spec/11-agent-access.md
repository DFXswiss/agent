# 11 Delegated agent access (KOR-24)

Status: binding.
Decided in ADR-056; the pairing from another computer (§5.4) in ADR-067 (KOR-42); the account of an
agent alone (§5.5, rule E-27) in ADR-071 (KOR-62); the agent's own identity as a sub-principal, real revocation and the
orchestrator on platform hardware (§5.6, §11) in ADR-082 (KOR-57).
Extends
`02-data-model.md` (§2), `03-api.md` (§3, §4, §11), `04-crypto.md` (§3, §7, §9) and `06-web.md` (settings,
invitation).
The user's own AI agent pairs with the account through one passkey gesture and then sets the account
up with the agent tool `agent-platform` (repository `agent`).

**One account model (ADR-563, rule E-55; built by AUTH-04 and AUTH-07).**
This document describes the built state.
ADR-563 supersedes its distinction between accounts of persons and accounts of an agent alone: the "account of an
agent alone" (§1, §5.5) becomes an ordinary account whose sign-in method is an access key; every check on whether an
account has a passkey goes; a pairing is confirmed by a fresh proof of any sign-in method of the account (a passkey
gesture, a password login or an access-key signature), never by the delegated agent key alone.
Delegated agents, their
keys and their scope (§6) stay, and so do the user's orchestrators (any number since ADR-432).
The changes per section
are in §13.

## 1. Terms

- Term: Agent
  - Meaning: A delegated access of one user, held by an AI agent on the user's computer, with its own key pair.
- Term: Main orchestrator
  - Meaning: ("Orchestrator" in the interface) a `confirmed` or `active` agent of a user.
    A user has any number of them at once, local and on the platform (E-63, ADR-432); a new pairing adds one and replaces none.
- Term: Pairing
  - Meaning: The agent's request to be connected; becomes the agent row once confirmed.
    Pairing ID = agent ID (UUIDv7, drawn by the agent).
- Term: Label
  - Meaning: `{"name","host"}` chosen by the agent (e.g. `Claude Code`, the computer's name); only sealed at the hub.
- Term: Request message
  - Meaning: The requester's optional personal message (rule E-28, KOR-64): the agent's in a pairing link (`t`), the inviter's in an org invitation package (`04-crypto.md` §4.6).
    Shown where the user approves, quoted as the requester's words, as plain text only.
- Term: Handover secret
  - Meaning: `r`: 32 random bytes drawn by the confirming browser and handed to the agent **only** over the loopback – or, for a remote pairing, sealed to the agent's key and relayed by the hub (§5.4).
    It yields the bundle key and the claim (§3).
- Term: Remote pairing
  - Meaning: A pairing of an agent on another computer than the confirming browser (server, container, SSH; ADR-067), chosen explicitly (`--remote`, `m=remote`, `remote` at the hub).
- Term: Agent code
  - Meaning: 10 characters (`XXXXX-XXXXX`) the agent tool shows for a remote pairing and the user types on the page (§3); not a secret.
- Term: Return code
  - Meaning: 8 characters (`XXXX-XXXX`) the page shows after confirming a remote pairing and the user gives to the agent; derived from `r`, checked by the tool before it claims (§3).
- Term: Account of an agent alone
  - Meaning: (rule E-27, ADR-071) an account that an agent created through an invitation without a person (§5.5): no passkey, the agent holds the identity like after a pairing.
    "Account without a passkey" is the state the hub checks (no active `hub.passkey` row); an account of a person never reaches it (its last passkey cannot be removed, `last_passkey`).
    **Superseded by ADR-563 §10 (AUTH-07):** no such state exists any more; the account is an ordinary account with an access key, and no rule depends on whether an account has a passkey.
- Term: Proof method
  - Meaning: the named way an agent proves possession of its keys at a registration or recovery without WebAuthn (`method`, today only `agent-signature-v1`: Ed25519 signatures over the texts of §3)

## 2. Data (hub schema, migrations `0010_agent_access.sql`, `0017_agent_remote_pairing.sql`, `0032_orchestrator_session.sql`)

`hub.agent`: `id uuid pk`, `user_id uuid null → principal` (null while `open`), `kem_pub bytea(32)`,
`sig_pub bytea(32)` (unique among rows that are not revoked), `state text` ∈ {`open`,`confirmed`,`active`,`revoked`},
`bundle_ct bytea null` (set while `confirmed` or `active`), `label_ct bytea null`, `claim_hash bytea(32) null` (both
set from `confirmed` on), `claim_misses integer`, `source text null` (the anonymous rate-limit source of an `open`
row, IPv6 by /64; cleared at the confirmation), `created_at`, `expires_at` (created + 600 s; the claim deadline),
`confirmed_at`, `claimed_at`, `last_used_at`, `revoked_at`, `replaces uuid null` (the agent this one revoked at its
confirmation; written only before ADR-432).
Revocation clears `bundle_ct`.
Any number of rows per user may be
`confirmed` or `active`: migration `0087_agents_alongside.sql` drops the unique index `agent_one_per_user` and makes the
index `agent_user_gen` on `(user_id, gen)` unique (ADR-432).
`hub.ceremony.pairing_id uuid null` and `hub.browser_session.pairing_id uuid null` (the login ceremony that confirms
a pairing, §5).
`hub.audit.agent_id uuid null` (§7).
Unclaimed rows (`open`, `confirmed`) are deleted one hour after
`expires_at` (job `agents.unclaimed_purge`); a user deleted as an orphan registration loses its agent rows.
Since rule
[E-66](../KONZEPT.md#e-66) (2026-12-08) every deleted or changed agent row is kept in `hub.row_history` without its
sealed bundles (`02-data-model.md` §2.10); no API reads it, so a removed agent stays unusable; the reset of an expired
handover (`handover_ct`) is a recorded exception as secret material.
Limits:
at most 3 unexpired `open` pairings per source and 10 000 in all (`429 rate_limited`), on top of the anonymous limit.
Org exports carry the agent rows of the org's users.
Migration `0017_agent_remote_pairing.sql` (ADR-067, additive): `remote boolean NOT NULL DEFAULT false`, `nonce bytea
null` (16 bytes, set exactly for a remote row), `handover_ct bytea null` (only on a `confirmed` remote row: from the
confirmation until the claim; cleared at the claim, the revocation and – by the job `agents.unclaimed_purge` – the
claim deadline; exported as null).
A remote pairing must be confirmed within 300 s of its creation (`expires_at` =
created + 300 s); its claim deadline is the confirmation + 600 s.
Migration `0032_orchestrator_session.sql` (KOR-57 stage b, ADR-082 §6, additive): `session.orchestrator_at
timestamptz null` (the task owner's latest request, §11), on `hub.agent` `device_id uuid null` and `device_sig
bytea(64) null` (set exactly with `session_id`: the session's device and its signature over the fingerprint of the
session's keys) and `handover_sig bytea(64) null` (the task owner's signature over `handover_ct`; set exactly with
`handover_ct` on a session row, cleared with it).
`handover_ct` is now also admitted on a `confirmed` session row; a
session row is never remote.
A session pairing's claim deadline is the confirmation + 120 s.

## 3. Crypto (labels prefixed with `P`, `04-crypto.md` §1; reference `agent_hub/crypto/agent.py`)

- Item: Fingerprint
  - Definition: `fp = b64u(SHA-256(P‖"agent-key\0"‖kem_pub‖sig_pub)[:16])` (22 characters)
- Item: Proof of possession
  - Definition: `pop = Ed25519_sig(P‖"agent-pair\0"‖canonical({"kem":b64u,"pairing_id":id,"sig":b64u}))`
- Item: Ids
  - Definition: `ids = canonical({"agent":agent_id,"user":user_id})`
- Item: Bundle key
  - Definition: `k = HKDF(r, info = P‖"agent-bundle-key\0"‖ids)`
- Item: Claim
  - Definition: `claim = HKDF(r, info = P‖"agent-claim\0"‖ids)`; the hub stores `claim_hash = SHA-256(P‖"agent-claim-hash\0"‖claim)`
- Item: Sealed identity (account of an agent alone, and the old form before ADR-082)
  - Definition: `info = P‖"agent-bundle\0"‖ids`; `inner = nonce12‖AES-GCM(k, identity bundle plaintext (§4.1), AAD = info)`; `bundle_ct = b64u(HPKE_seal(agent kem_pub, info, inner))` (base mode, suite of §1).
    Opening needs the agent's private key **and** `r`
- Item: Certificate **(ADR-082)**
  - Definition: `cert = b64u(Ed25519_user(P‖"agent-cert\0"‖canonical({"agent","gen","pub":{kem,sig},"user","v"})))`; `gen` ≥ 1 counted by the hub per user (one more than every earlier agent of the user); checked by every reader under the user's key from its verified log.
    `v` is 2 for every certificate issued since ADR-432; for a new pairing the hub accepts `v: 2`, or `v: 3` with exactly the kind of access it gives the agent; in a membership log a `v: 2` certificate is valid only in an entry with `alongside`, a `v: 1` one (ADR-082) in both forms.
    A `v: 3` certificate ([ADR-4880](../adr/4880-a-full-access-agent-proves-an-act-with-its-own-key.md)) also carries `access` (`full` or `session`) in its text; hub, runner, web client and tool read it, and no page issues it yet.
    A certificate of an older form names no kind, and nobody reads that as `full`
- Item: Act of an agent **(ADR-4880)**
  - Definition: `Ed25519_agent(P‖"agent-act\0"‖canonical({"act","agent","challenge","content","expires","person","target","v"}))`; `v` is 1; `challenge` = 32 random bytes the hub drew for this act, `content` = SHA-256 of its exact content, `expires` = five minutes later (`agent_hub/agents/proof.py`).
    The target of an act that belongs to an organization is `<org>/<name>` (`act_target`), so its signature holds in no other organization
- Item: Sealed user anchor **(ADR-082)**
  - Definition: as the sealed identity, with `info = P‖"agent-user\0"‖ids` and the plaintext `canonical({"cert","kem","sig"})` (the user's public keys and the certificate): `user_ct`.
    The agent trusts its user's keys only from it, so a hub that does not know `r` cannot swap the user
- Item: Sealed label
  - Definition: `label_ct = b64u(HPKE_seal(user identity kem_pub, P‖"agent-label\0"‖ids, body JSON {"host","name"}))`; each text 1–64 characters, no leading/trailing space, none of the Unicode categories Cc, Cf (bidi, zero-width), Zl, Zp, Cs, Co, Cn
- Item: Request message
  - Definition: 1–500 characters under the rules of the sealed label (no leading/trailing space, none of Cc, Cf, Zl, Zp, Cs, Co, Cn); `check_message` / `isMessageText`.
    It travels where the request's other texts travel and is never sent to the hub in clear: in the fragment of a pairing link like `a` and `h`, inside the sealed invitation package like `org_name`
- Item: Agent key ID
  - Definition: `agent.<32 hex>` = agent ID without dashes; signatures Ed25519 with `sig` (`agent-request-v1`)
- Item: Crockford base32
  - Definition: `crockford32(bytes)`: the bit string big-endian, 5 bits per character of `0123456789ABCDEFGHJKMNPQRSTVWXYZ`, the last one padded with zeros
- Item: Agent code (remote)
  - Definition: `code = crockford32(SHA-256(P‖"agent-code\0"‖canonical({"fp","mode":"remote","nonce":b64u(nonce),"origin","pairing_id"})))[:10]`, shown `XXXXX-XXXXX`; `nonce` = the hub's 16 bytes of the pairing, `origin` = the hub's origin as in the link (`https://host[:port]`, no trailing slash)
- Item: Handover (remote)
  - Definition: `handover_ct = b64u(HPKE_seal(agent kem_pub, P‖"agent-handover\0"‖ids, canonical({"k":<platform root key of the build, b64u>,"r":b64u(r)})))` (base mode); the plaintext must be exactly canonical
- Item: Return code (remote)
  - Definition: `back = crockford32(HKDF(r, info = P‖"agent-return\0"‖ids))[:8]`, shown `XXXX-XXXX`
- Item: Typed code
  - Definition: input of either code: upper-cased, spaces and dashes removed, `I`/`L` read as `1`, `O` as `0`; then exactly 10 (8) characters of the alphabet, else refused
- Item: Account text (alone)
  - Definition: `P‖"agent-account\0"‖canonical({"agent":agent_id,"agent_pub":{kem,sig},"invite_id","method","pub":{kem,sig},"user":user_id})`; signed by `sk_inv` of the invitation (`inv_sig`), by the new identity (`id_sig`) and by the new agent key (`agent_sig`), §5.5
- Item: Recover text (alone)
  - Definition: `P‖"agent-recover\0"‖canonical({"agent","agent_pub":{kem,sig},"challenge":b64u(32 B of recovery/begin),"method","user"})`; signed by the identity opened with the recovery code (the `proof` of `recovery/finish`) and by the new agent key (`agent_sig`), §5.5
- Item: Own handover (alone)
  - Definition: the agent draws `r` itself and seals the identity to itself (`bundle_ct`), the label (`label_ct`) and `claim_hash` exactly as above; nothing is claimed, the hub stores the row `active`

Why `r` is inside the bundle encryption: the hub never sees `r`, so neither a hub that swapped the agent key nor a hub
that put its own key into a phishing link can open `bundle_ct`, and a hub cannot hand the agent an identity of its own
choosing (AES-GCM under `k` authenticates the bundle).
Vectors: `contracts/vectors/agent.json`; all three
implementations check them.

## 4. API

- Endpoint: `POST /v1/agent-pairings`
  - Auth / right: anon
  - Request → Response: `{pairing_id,pub:{kem,sig},pop,remote?}` → `{pairing_id,expires_at}`, for `remote: true` plus `remote: true, nonce` (b64u 16 B, drawn by the hub; deadline 300 s); without `remote` (or `false`) the answer is exactly as before; same ID with the same keys and mode → the stored answer, other keys, another mode or keys of another pairing → `409 id_conflict`;
    bad proof → `401 signature_invalid`; limits of §2 → `429 rate_limited`
- Endpoint: `GET /v1/agent-pairings/{id}`
  - Auth / right: anon
  - Request → Response: → `{pairing_id,pub:{kem,sig},state:"open"|"confirmed",expires_at}` (a remote pairing adds `remote: true, nonce`) while open or confirmed and before the deadline; otherwise (unknown, claimed, revoked, expired) `404 pairing_unknown`; signed by a user (browser session or agent) the answer adds `gen`, the generation the user's certificate of this pairing names (ADR-082 §9.1)
- Endpoint: `POST /v1/passkeys/login/begin`
  - Auth / right: anon
  - Request → Response: `{pairing_id?}`: optional; a pairing that is not open before its deadline → `404 pairing_unknown`.
    The ceremony and the session it creates carry the pairing ID
- Endpoint: `POST /v1/me/agents`
  - Auth / right: browser session; the user's agent with full access (ADR-5003): with its own identity, or on an account without a passkey with the identity it holds (KOR-62); every other agent `403 forbidden`
  - Request → Response: `{pairing_id,bundle_ct,label_ct,claim_hash,handover_ct?}` → `{agent_id}`; `handover_ct` (§3) is required for a remote pairing (`400 handover_required`) and refused for a loopback pairing (`400 handover_unexpected`); a remote confirmation sets the claim deadline to confirmation + 600 s and notifies the user (`agent_paired_remote`, §8.4);
    the session must have been created by a ceremony tagged with this pairing at most 300 s ago (`403 pairing_gesture_required`); the pairing must be `open` before its deadline (`404 pairing_unknown`).
    The confirmation revokes no other agent of the user (ADR-432): the user's other orchestrators stay `confirmed` or `active`, `replaces` is no longer written and no live stream is closed.
    A repeat with identical values (including `handover_ct`) → the same answer (nobody notified again), other values → `409 id_conflict`.
    New form (ADR-082 §2, §9): `{pairing_id,label_ct,claim_hash,handover_ct?,gen,cert,user_ct,batches:[{org,expected_seq,entries,wraps}],cred_wraps}` instead of `bundle_ct`; `gen` must be the user's next generation (`409 agent_gen_mismatch`, `detail.expected`), `cert` verify under the user's registered identity (`401 signature_invalid`);
    one batch for every org in which the user is an active member, each adding exactly this agent (`agent_add` by the user with `gen`, `cert` and `alongside: true`, ADR-432) through the ordinary append rules (`409 agent_batches_incomplete`, `detail.orgs`), without an entry that `POST /v1/orgs/{org}/log` refuses (`invite`, `invite_revoke`, a device `accept`:
    `400 request_invalid` at `/batches/{i}/entries/{j}`), and a wrap of the user's current `CK` epoch to the agent (`detail.expected`); confirmation, batches and wraps in one transaction, log frames after the commit.
    The old form (`bundle_ct`) from a browser or an own-identity agent, or for a session's pairing → `409 client_outdated`; the agent of an account alone keeps both forms for an agent.
    `claim` (optional, ADR-5003 §8): an own-identity agent claims for the new agent in the same transaction (a standby agent behind a recovery code); from anybody else or beside `handover_ct` → `400 request_invalid` at `/claim`, a claim that does not match `claim_hash` → `claim_invalid`, and nothing is stored
- Endpoint: `GET /v1/me/agents`
  - Auth / right: user
  - Request → Response: `?state=&before=&limit=&sort=` (all optional) →
    `{agents:[{agent_id,state:"confirmed"|"expired"|"active"|"revoked",label_ct,created_at,confirmed_at,claimed_at,last_used_at,revoked_at,replaces:<agent id>|null,remote}]}` of the user, newest first (`expired` = confirmed, never claimed, past the deadline; `replaces` = the main orchestrator this one replaced at its confirmation before ADR-432, or at a recovery;
    null for every later confirmation); any number of rows may be `confirmed` or `active` (ADR-432).
    Every row adds `own_identity`, `held_identity` (it held a copy of the user's identity), `pub:{kem,sig}`, `gen`, `cert` (own-identity agents, else null), `revoked_reason` and `session_id` (the orchestrator session on DFX hardware, §11; else null) (ADR-082).
    `full_access` is true for an active local agent and the active hosted orchestrator, never for an orchestrator made from a session; the web client offers only for them to confirm the full access in the logs (`06-web.md` §8.3), and the hub decides nothing by it.
    With a parameter one page newest first: `state` `live` (`active`, or `confirmed` before the claim deadline) or `ended` (`revoked` or `expired`), `limit` 1-200 (default 50), `before` the `next_before` of the previous page;
    it adds `next_before`, `total` (the agents of the caller under `state`, counted in the statement of the page up to 10001) and `live_held` (any live agent of the caller held a copy of the caller's identity, whatever the page holds) (`contracts/changes/LISTS-ACCOUNT.md`).
    `sort` asks for a page as well, by the creation, `newest` or `oldest` first; a cursor belongs to its order, and one of `oldest` to its `state` as well (`contracts/changes/LISTS-VIEWS-ACCOUNT.md`)
- Endpoint: `DELETE /v1/me/agents`
  - Auth / right: user
  - Request → Response: → `{revoked}`: every confirmed or active agent of the user revoked at once
- Endpoint: `DELETE /v1/me/agents/{id}`
  - Auth / right: user
  - Request → Response: → `{}`; state `revoked`, sealed identity deleted; unknown or foreign → `404 not_found`; already revoked → `{}`
- Endpoint: `POST /v1/agent/claim`
  - Auth / right: agent key, state `confirmed` (`agent:confirmed`)
  - Request → Response: `{claim}` (b64u 32 B, §3) → `{agent_id,user_id,bundle_ct,label_ct,created_at,claimed_at}`; wrong claim → `401 claim_invalid` (counted; the fifth wrong claim deletes the pairing); past the deadline → `404 pairing_unknown`; repeat when `active` with the right claim → the same answer;
    an own-identity agent gets `user_ct`, `identity: "own"`, `gen`, `migrate: false` instead of `bundle_ct` (as `GET /v1/agent/me`); the fifth wrong claim of an own-identity row revokes it (`unclaimed`) instead of deleting it
- Endpoint: `GET /v1/agent/me`
  - Auth / right: agent key, state `active` (`agent`)
  - Request → Response: → `{agent_id,user_id,bundle_ct,label_ct,created_at,claimed_at}`; with `identity` (`own`: `user_ct`, `gen`; `user`: `bundle_ct`) and `migrate` (holds the identity and the user has a passkey; then `migrate_gen`, ADR-082 §5)
- Endpoint: `GET /v1/agent/handover`
  - Auth / right: agent key, state `confirmed` (`agent:confirmed`)
  - Request → Response: → `{agent_id,user_id,handover_ct}` of a confirmed remote pairing before its claim deadline; a loopback row, a claimed, revoked or expired one → `404 pairing_unknown`; read resource `agent.handover`
- Endpoint: `POST /v1/agent/identity`
  - Auth / right: agent key, state `active` (`agent`)
  - Request → Response: `{gen,cert,user_ct,batches,cred_wraps}` → `{agent_id,gen}`: an agent that holds its user's identity converts itself (ADR-082 §5): entries by the user (signed with the identity it holds), checked as for `POST /v1/me/agents`; sets `own_identity`, deletes `bundle_ct`, audit `agent.identity`; only for an account with a passkey (`403 forbidden`);
    an identical repeat → the same answer, other values → `409 id_conflict`
- Endpoint: `POST /v1/sessions/{id}/orchestrator`
  - Auth / right: browser session of the task owner or the owner's agent with full access (`owner`, ADR-5003), with or without a passkey of the account; the agent of a session, a device or another reader `403 forbidden`, a session the user cannot read `404 not_found`
  - Request → Response: `{}` → the answer of the `GET` below; the session must be a main session (`not_main`) of a task in the owner's private organization – private, created by the owner, no other active user member (`not_private`) – on an active platform device (`not_platform`), `working` or `idle` (`not_running`), else `409 orchestrator_unavailable` with `detail.reason`;
    sets `session.orchestrator_at`, audit `session.orchestrator`, hint `session.orchestrator {session_id}` to the device.
    While the session has a live pairing (open, confirmed or active) the answer is unchanged and nobody is hinted
- Endpoint: `GET /v1/sessions/{id}/orchestrator`
  - Auth / right: browser session of the task owner or the owner's agent with full access (`owner`); the agent of a session, a device or another reader `403 forbidden`, a session the user cannot read `404 not_found`
  - Request → Response: → `{session_id,device_id,available,reason,requested_at,pairing}` with `pairing` = null or `{pairing_id,pub:{kem,sig},fp,device_sig,state:"open"|"confirmed"|"active",expires_at,handover}` (the newest live pairing of the session; `handover`: the handover is stored); read resource `session.orchestrator`
- Endpoint: `POST /v1/device/orchestrator-pairings`
  - Auth / right: device of the session (`device:session`)
  - Request → Response: `{session_id,pairing_id,pub:{kem,sig},pop,fp,device_sig}` → `{pairing_id,expires_at}` (created + 600 s); another device `403 forbidden`, unknown session `404 not_found`; the session as above and a request it has not answered yet (`409 orchestrator_unavailable`, `not_requested`);
    bad proof of possession or `device_sig` (§11) under the device's registered key `401 signature_invalid`; `fp` not the fingerprint of `pub` `400 request_invalid`; replaces an open pairing of the session; the same keys of an expired open pairing open it anew;
    an active pairing or a confirmed one before its claim deadline, used keys, keys of a live agent or the same ID with other values `409 id_conflict`; an identical repeat of a live pairing → the stored answer.
    Audit `agent.pairing` (actor the device)
- Endpoint: `GET /v1/device/sessions/{id}/orchestrator`
  - Auth / right: device of the session (`device:session`)
  - Request → Response: → `{session_id,user_id,requested_at,requested,pairing}`; `user_id` = the task owner; `requested`: asked after the newest pairing of the session was registered and still allowed (draw and register keys); `pairing` = null or `{pairing_id,state,expires_at,handover:null|{ct,sig},claim}`;
    `claim`: the hub's stored measurement of the claim in the session's VM (`hub.agent.vm_claim`: `claimed`, `missing` - the hub orders the restore - or null while the device reported nothing; ADR-320 §4), which the Telegram channel needs before it answers a text "reconnecting" (ADR-706); read resource `device.orchestrator`.
    `GET /v1/device/state` lists the same work as `orchestrators: [{session_id,step:"keys"|"handover"|"revoked"|"restore",pairing_id}]` (the reconcile of a missed hint; `revoked`: a pairing of this device was revoked – replaced, disconnected, suspended, unfit or its session ended –, so the guest ends it and deletes its keys and the device deletes the state it keeps of it;
    of the newest 200 of them those whose session runs or has ended, first in the list, and the newest pairing of a running session also behind 200 newer ones; a repeat changes nothing;
    `restore`: the device measured the active orchestrator's claim `missing` in the session's VM and keeps its state, which it puts into the VM, ADR-320 §4; every revocation of a session orchestrator also hints its device)
- Endpoint: `POST /v1/agent-pairings/{id}/orchestrator-handover`
  - Auth / right: browser session of the task owner or the owner's agent with full access (`owner`, ADR-5003); the agent of a session `403 forbidden`
  - Request → Response: `{ct,sig}` → `{pairing_id,session_id}`: `ct` the handover of §3 sealed to the session's key, `sig` the signature over it (§11) of the one that confirmed the pairing, the owner's checked under the registered identity (`401 signature_invalid`);
    only for a `confirmed` session pairing of the user before its claim deadline (`404 pairing_unknown`) while the session is allowed (`409 orchestrator_unavailable`);
    identical repeat → same answer, other values `409 id_conflict`; audit `agent.handover`, hint `session.orchestrator`
- Endpoint: `POST /v1/agent-accounts`
  - Auth / right: anon (KOR-62)
  - Request → Response: `{invite_id,user_id,identity:{kem_pub,sig_pub},recovery:{recovery_id,bundle_ct},cred_wrap:{epoch:1,wrap,sig},agent:{agent_id,pub:{kem,sig},bundle_ct,label_ct,claim_hash},proof:{method,inv_sig,id_sig,agent_sig}}` → `{user_id,agent_id}`; the invitation as for `register/begin` (open user invitation with a known `pk_inv`, else `404 invite_unknown`);
    `identity`, `recovery`, `cred_wrap` as for the first passkey of `register/finish` (`params_invalid`, `wrap_unauthorized`); a wrong signature `401 signature_invalid`; a taken user, recovery or agent ID or agent key `409 id_conflict`; sealed values under 48 bytes `400 request_invalid`; an identical repeat → the same answer, nothing changed.
    Stores the account without a passkey and the agent `active` (§5.5)
- Endpoint: `POST /v1/recovery/finish` with `agent`
  - Auth / right: anon (KOR-62)
  - Request → Response: `{user_id,challenge,proof,agent:{agent_id,pub,bundle_ct,label_ct,claim_hash,method,agent_sig}}` → `{user_id,agent_id}`; `proof` over the recover text (§3); on an account with a passkey the other agents, the passkeys and the code stay (ADR-5003 section 6); a wrong signature `401 signature_invalid` (the challenge is used up as for a person)
- Endpoint: `GET /agents.md`
  - Auth / right: anon (not under `/v1/`)
  - Request → Response: the guide for AI agents of the web build (emitted from its one source `src/agent_platform/guide.md`, ADR-492), `text/markdown`

Key resolver `agent.`: unknown, `open`, or `confirmed` past its deadline → `key_unknown`; `revoked` or user disabled
→ `key_revoked` (response-signed, like devices); `confirmed` → only `POST /v1/agent/claim` and `GET /v1/agent/handover`; `active` → §6.
New auth
class `agent` (routes `/v1/agent/*`), principal kind `agent` (acting for its user, audit actor `user`).
Rate limit as a
browser session (600/min per key).
Error codes (new, `03-api.md` §11): `pairing_unknown` (404),
`pairing_gesture_required` (403), `claim_invalid` (401), `handover_required` (400), `handover_unexpected` (400),
`orchestrator_unavailable` (409, §11); client-only `pairing_mismatch`.

## 5. Flows

### 5.1 Existing account
1. Agent: generate fresh keys, `POST /v1/agent-pairings`, listen on `127.0.0.1:<random port>` (§8.2), open
   `<origin>/connect#p=<id>&f=<fp>&c=<port>&a=<name>&h=<host>[&t=<message>]` in the user's default browser (`t`: the
   optional request message of `pair --message`, §3).
   The link is never a program argument: the browser opens a
   redirect file (`0600`, a random name in the state directory, removed when the wait ends) whose only content forwards
   to the link (`register` opens its link the same way, §5.2).
   A sandboxed browser (a snap or Flatpak package) cannot
   read the state directory and shows an error page; for that case and for a browser that shows no page, stderr names
   `pair --no-browser` and that file, never the link.
2. Browser `/connect`: read and remove the fragment; `GET /v1/agent-pairings/{id}`; refuse unless state `open` and
   `fp` matches the returned keys (`pairing_mismatch`, "This link is not valid").
   Show, as text the link supplied, the
   agent's name and computer, the agent's request message when the link has one (a quote marked as the agent's words,
   as stated by the link; without `t` nothing is shown), the age of the request, and the warning "Only
   confirm if you have just asked your AI agent on this computer to connect", and that the agent becomes the user's
   orchestrator with **full access** to the account and can do everything the user can, and that the user's other
   orchestrators keep working (ADR-432: nothing is replaced) – plus one button "Confirm with passkey".
   The page uses
   plain words, no key jargon (concept idea 30).
3. Gesture: login ceremony with `pairing_id` (PRF unlocks the identity; without PRF the usual unlock of `06-web.md`
   §3 – remembered browser key or recovery code – comes first).
   Then draw `r`, compute `k`, `claim`, the sealed
   identity, the sealed label and `claim_hash`, and `POST /v1/me/agents`, signed by the new session; no other agent of
   the user is revoked.
   On `pairing_gesture_required` (more than 300 s passed) the page offers the gesture again.
4. The **same tab** submits a top-level form POST (`application/x-www-form-urlencoded`, fields `p`, `u` (the user ID),
   `r` (b64u), `k` = platform root key of the build; no window, frame or fetch) to `http://127.0.0.1:<port>/agent-pairing`
   (CSP `form-action 'self' http://127.0.0.1:*`); `r` never appears in a URL or the history.
   After the confirmation
   the claim deadline is at most 60 s.
5. Agent: §8.2; `POST /v1/agent/claim {claim}`, opens the identity with its key and `r`, checks that the identity's
   public keys equal `GET /v1/me.identity` (a consistency check; the authenticity comes from `k`), stores its state
   and answers the browser with `303` to `<origin>/settings?agent=connected` (`<origin>` from its own state, never
   from the request; on failure `?agent=failed`).
   The settings page reads the state from `GET /v1/me/agents`, never
   from the query.

### 5.2 New account (invitation)
1. Agent (`register`, §8.4): reads the invitation link from stdin or `AGENT_PLATFORM_INVITE` (never the command line),
   checks it with `POST /v1/invites/lookup` (`invite_registered` → `hub_refused`), creates the pairing as in §5.1
   step 1 and opens `<origin>/invite#<code>&p=…&f=…&c=…&a=…&h=…[&t=…]&u=<display name>` (the code stays the first part; the
   parameters follow after `&`) through a redirect file as in §5.1 step 1.
   The link carries the invitation code and is
   never printed.
2. Browser `/invite`: the parameters after the code must be exactly a pairing link (§5.1) and at most one `u` of 1–80
   characters after trimming; anything else, a fingerprint that does not match, or a pairing that is not open ends in
   the invalid state before anything is created ("This link is not valid" / "Connection request expired").
   Without
   parameters the invitation is unchanged; without `u` the name field is shown as before.
3. The registration (`04-crypto.md` §5.1, the KOR-22 screens) shows the agent block – name and computer as the link
   states them, the agent's request message if the link has one, full access, one of the user's orchestrators (the others stay connected, ADR-432), the warning of §5.1 step 2 – and uses `u` as display name (no name
   field; changeable later in the settings).
   The sign-in after the new passkey (gesture 2) is the pairing-tagged
   ceremony.
   An org invitation does the same, for a new user and for an existing account signing in from the page.
   If the pairing expired before the sign-in (`pairing_unknown`), the page says so and the next sign-in finishes the
   account without the agent.
4. After the private organization is created (or the org invitation accepted) the page continues on `/connect` with
   the pairing in the route state instead of a fragment: it confirms at once with the identity the registration
   unlocked (§5.1 step 3; a new gesture on
   `pairing_gesture_required`) and hands over (§5.1 step 4).
   The user creates the passkey and does nothing else.
5. Agent: §5.1 step 5; `register` returns like `pair`, plus the invitation's `scope` and the display name.

### 5.5 Account of an agent alone (rule E-27, ADR-071)
No person, no passkey, no browser in any step.
The invitation and the limits of a registration apply as for a person.

> **Superseded by ADR-563 (AUTH-04, AUTH-07):** registration, sign-in and recovery of this section become those of the
> access key (`04-crypto.md` §5.14; `register --key` instead of `register --own-account`, `POST /v1/keys/register`
> instead of `POST /v1/agent-accounts`); no recovery code is made unless asked for (ADR-563 §9, superseding ADR-071
> §2); step 5 becomes the general rule that a pairing is confirmed with a fresh proof of a sign-in method of the
> account – here the access key's signature – for every account alike.
> Existing accounts convert as ADR-563 §15.3.

1. Agent (`register --own-account`, §8.4): reads the invitation link from stdin or `AGENT_PLATFORM_INVITE`, checks it
   with `POST /v1/invites/lookup`, reads `/v1/config` (hub key to pin; the platform root key unless
   `--platform-root-key` names it).
   It draws the user ID (UUIDv7), the identity, a recovery code with its recovery
   slot (`04-crypto.md` §4.1; a real code, not the unset slot: without a passkey the code is the account's only way to
   another computer), `CK_1` with its self-wrap signed by the identity, its own agent key pair and agent ID, and its own
   `r` (§3 "own handover"), and signs the account text three times.
2. Hub (`POST /v1/agent-accounts`): checks the invitation, the identity key, the self-wrap and the three signatures and
   stores in one transaction what a passkey registration stores without the passkey (principal, identity, settings,
   recovery slot, `cred` epoch 1 and the wrap, the invitation bound to the user) and the agent row `active`
   (`confirmed_at` = `claimed_at` = now, `replaces` null).
   Audit `agent.register` (`agent`, `invite_id`, `method`) and
   `invite.register`.
   The orphan job releases the account like any registration whose invitation stays unused.
3. Agent: stores its state exactly as after a pairing (§8.1) and does what the web client does after a registration:
   a platform invitation founds the private organization (`genesis{private:true}` with `platform_invite_id`, the
   profiles with its display name), an organization invitation is accepted (`org join`).
   The result carries
   `agent_id`, `user_id`, `display_name`, `scope`, the organization and the recovery code (`secret_fields`).
4. Move to another computer (`recover --hub`, the recovery code on stdin): `POST /v1/recovery/begin`, the recovery slot
   opened with `KEK_rec`, fresh agent keys and own `r`, `POST /v1/recovery/finish` with `agent` and the recover text
   signed by the identity and the new agent key.
   The hub makes the new agent an active main orchestrator in one transaction and, on an account without a passkey, revokes the previous one (`replaces` set, its streams closed).
   It marks the proof ceremony used, audits `auth.recovery {step: finish}`
   and `agent.register {agent, method}` and notifies the user (`recovery_finished`, target the new agent).
   The tool
   stores the state and replaces the recovery code at once (`PUT /v1/me/bundles/recovery`, `recovery new`); on an account with a passkey the code stays the person's (`recovery_code_kept`).
   When the hub knows no person's code under it, the tool derives the standby agent of the code (ADR-5003 §8, label `agent-standby\0`) and becomes that agent: nobody is revoked and the code stays as it is (`recovery_code_kept`).
5. A further orchestrator without the code: the new agent starts a remote pairing (`pair --remote`, §5.4);
   the current agent runs `agents confirm --link --code`, which does what the page does (link and hub agree, the typed
   agent code matches, identity, label and handover sealed with a fresh `r`) and `POST /v1/me/agents` signed with its
   agent key – admitted without a gesture because the account has no passkey; then it gives the new agent the return
   code.
   Both stay active (ADR-432); the current one ends only when it is revoked (`agents revoke`).
   On an account with a passkey an agent of its own identity with full access confirms with its own key instead (ADR-5003):
   the certificate has the form `v: 4` and names the confirming agent (`via`, `04-crypto.md` §4.7), and the new agent ends when the confirming one is revoked.
   An agent that still holds a copy of the person's identity is refused there (`403 forbidden`).

An account of an agent alone is a valid state everywhere: lists, members, settings, recovery, audit, usage and
billing, leaving and removal work on users without regard to passkeys; the web client shows it as a member with its
display name.
After a hub restore its agent row is exported revoked like every agent row: the agent takes the account
back with `recover` and the recovery code (not with a pairing).
It never signs in to the web client (it has no passkey); a passkey added later through the recovery
of the web client makes it an account of a person (then §6's exception and idea 34 apply).

### 5.3 Revocation
Settings "Connected agents" shows every orchestrator of the person (name, kind - local or on the platform -, place,
last use) and the history of earlier ones.
"Disconnect" per entry (the dialog says that this agent loses all access
at once, that what it has already read stays with it and that the other orchestrators keep working) →
`DELETE /v1/me/agents/{id}`; "Disconnect all agents" → `DELETE /v1/me/agents` (→ `{revoked: n}`).
An agent may revoke
agents of its user too (also itself).
In the same transaction the sealed device requests the agent signed become `failed` (`key_revoked`), and its challenges and its proven acts nobody acted on yet are void (ADR-4880).
The agent's next request is answered `401 key_revoked`; the agent tool deletes
its local state and reports `agent_revoked` with the next step "pair again".
A new pairing revokes nobody (ADR-432);
the only flow that revokes without being asked to revoke is the recovery of an account without a passkey (§5.5).

### 5.6 Own identity, replacement and revocation (ADR-082)
The confirming browser (or an agent, `agents confirm`) sends instead of the sealed identity the
certificate, `user_ct` and one append batch per organization of the user: `agent_add{by: user, alongside: true}` with
the hub's generation (ADR-432: the user's other agents in that log stay; an entry without `alongside` is
`409 client_outdated`) and wraps of every epoch it holds to the new agent, plus the `CK` wraps; the hub stores everything in one transaction
(`04-crypto.md` §4.7).
The agent then signs as itself (`by`, `author`, `wrapped_by`, credential `author`, device
request `user` = its agent ID) with its user's rights (§6).
Revocation removes it from every log with the rotation of
everything it read (by the user's client – browser or the new agent – or by itself as `pending`), followed by the
rotation of the user's `CK`; the hub refuses its key at once.
An agent that still holds the user's identity (paired
before ADR-082) converts itself on its next command (`POST /v1/agent/identity`) and deletes the copy; a copy made
earlier keeps its reach (no rekey, ADR-082 §5).
Its certificate names the access `full` (ADR-4880), so it goes on signing its person's acts on GitHub; while a device of an organization does not read that form (`409 peer_outdated`), the agent stays as it is and a later command converts it.
The old confirmation form is refused for accounts with a passkey
(`409 client_outdated`).

### 5.4 Pairing from another computer (remote, ADR-067)
For an agent that has no listener on the user's computer (server, container, SSH).
Chosen explicitly only; the tool
never falls back from loopback to remote.

1. Agent (`pair --remote`, `register --remote`, §8.4): fresh keys, `POST /v1/agent-pairings {…, remote: true}`; the
   answer must echo `remote: true` and a nonce, else the tool reports `hub_too_old` (an old hub refuses the field with
   `400 request_invalid`).
   The tool computes the agent code (§3) and returns at once
   `<origin>/connect#p=<id>&f=<fp>&m=remote&a=<name>&h=<host>` (exactly these five parameters, plus `t` with
   `--message`) and the code; the agent
   gives both to its user in its conversation.
   The pending pairing stays in `pending.json` (§8.1).
2. Browser `/connect`: as §5.1 step 2, plus: the link's mode must agree with the hub's `remote` (both ways, else
   "This link is not valid"); a remote pairing needs a nonce.
   The page shows the warning "This AI agent runs on
   **another computer** (<host as the link states it>).
   Continue only if **you** just asked your own AI agent to
   connect and it showed you this page and a code.
   Whoever controls this agent gets full access to your account.",
   visually distinct from the loopback page (the replacement notice stays), and asks "Type the code your AI agent shows
   you".
   It computes the code from the link's fingerprint and pairing ID, the hub's nonce and its own origin, never
   shows it, and enables "Confirm with passkey" only when the typed code (normalised, §3) equals it.
3. Gesture and confirmation as §5.1 step 3; the body carries `handover_ct` (§3, `k` = platform root key of the build).
   No loopback form.
   The hub notifies every client of the user (`agent_paired_remote`) and gives 600 s to claim.
4. The page shows the return code with "Give this code to your AI agent" and "Waiting for your agent", and then the
   result from `GET /v1/me/agents` (the row turns `active`, or `expired`/`revoked`).
5. Agent (`pair --wait --return-code <code>`): `GET /v1/agent/handover` with its key, opens `handover_ct`, compares the
   user's code with the return code of `r` and only then claims (`POST /v1/agent/claim`), opens the identity, checks it
   as §5.1 step 5 and the root key against `/v1/config`, stores its state and deletes the pending pairing.
   One
   mismatch ends the pairing (`pairing_failed`): a hub that forged the handover (its own `r'`) does not know the code
   the page derived from the browser's `r` and gets one attempt with 40 bits.
6. New account (`/invite` with the remote parameters, §5.2): the page shows the warning and asks for the agent code
   **before** the passkey is created (a wrong or missing code creates no account); the mode travels in the route
   state to `/connect`, which confirms with the identity the registration unlocked, sends `handover_ct` and shows the
   return code.

Banner: while one of the user's orchestrators (`confirmed` or `active`) is a remote one, every web client shows in the
shell "One of your orchestrators runs on another computer (<host>), connected <time>" with "Disconnect" (the newest
remote one; the settings list shows every one, ADR-432); it comes from
the row (`remote` of `GET /v1/me/agents`), so no read state of a notification hides it; a client that is open while
the pairing is confirmed elsewhere loads the list again when the notification `agent_paired_remote` (or
`agent_revoked`) arrives, so the banner appears there at once.
Both notification and banner
are in-app only (no e-mail or push in this version).
The settings list marks such rows "another computer".

## 6. Scope of an agent: everything its user can do (`agent_hub/agents/scope.py`)

Decision of the owner (2026-11-23, ADR-056 §4): an agent connected with its own key may do everything a person
connected with a passkey may do.
The pipeline admits an `active` agent on **every** route of the authentication
classes `browser` and `agent` (and on anonymous routes), with the user's rights and without any filter on body or
query.
Equality is the default for routes added later; rule [E-49](../KONZEPT.md#e-49) makes it binding for rights and
attribution too, also for an agent with its own identity (§5.6).

**Never less than the person** ([E-107](../KONZEPT.md#e-107), [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md)).
An agent with full access is never refused, limited, delayed or silently ignored where its user is not, and being an agent is never by itself a reason for another result.
The same action has the same effect, also in what the hub accepts, keeps and applies afterwards.
No command sends the user to the web page for something it was asked to do, and none reports success when a part of its effect was refused.
There are no exceptions.
The agent has exactly its user's rights and never more; a revoked or replaced agent has none, and a session without full access keeps its limits.
Where a step is a WebAuthn gesture, the hub and any device that verifies the approval accept the agent's own signature instead, made with its key under full access; nobody copies a passkey, imitates a gesture or records an agent's act as the user's own gesture.
**What this specification still keeps for the person describes the built state, not a permission**: here, in the sections 4, 5, 8, 11 and 11a and in every other specification such a step is a defect, listed with the group that opens it in ADR-4749 section 4.

The routes the gate still refuses to every agent (`EXCEPTIONS`, one list; each a defect to be opened, ADR-4749 B1 and D1): `POST /v1/workgroups/{wg}/release-approvals`, and `POST /v1/vnc/{request}/passes` (below).
The client end of a VNC tunnel
(`GET /v1/vnc/{request}`) is admitted and decided by its handler: the key that acts as the signer of the request holds it, so an agent with its own identity holds the screens it asked for itself for its user (ADR-106 section 3b).
Every other key of the user is closed before anything is relayed unless it presents the person's unused one-time pass to that one screen (ADR-106 section 3a), and an agent paired to a platform session, also the hosted orchestrator's, gets none (`human_only`); for the person's own agents, the hosted orchestrator included, both are defects to be opened (ADR-4749 D2 and D3).
`POST /v1/vnc/{request}/passes` (the pass for the helper on the person's computer, ADR-106 section 3a) is refused to an agent like every other route of this list.
A person's own act on GitHub ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md), [ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)) is given by an agent with full access with its own signature (ADR-4749 group C).
It sends the device request `github.person_act` it sealed and signed itself (`POST /v1/orgs/{org}/person-acts`, `SELF_SIGNED`): with its own key once a log names its full access, or with the person's identity when it holds that one.
The hub checks the agent in the transaction of the act, the audit names agent and person, and the person is told (`agent_act`).
It needs no open browser, no sign-in and no passkey of the person.
A log names it since the confirmation at `/connect`, since the agent's own conversion, or since the person's statement under "Connected agents" (one confirmation for all of the person's agents whose access no log names, a hosted orchestrator among them).
While no log names it, or while the executor is of an older version (`409 peer_outdated`), the agent asks instead: `request` is null, the person confirms exactly this act, and their browser signs it; without that confirmation the hub answers `403 forbidden` (`human_only`).
Where no executor is reachable at all the tool asks nobody and says `no_device`.
`POST /v1/orgs/{org}/person-pulls`, `GET /v1/orgs/{org}/person-acts/{act}` and `PUT /v1/me/github-account` are admitted to the person's own agents.
An agent's name of an account proves nothing: for a repository the hub does not keep, GitHub names the account to the central executor before anything is read or shown.
The three that change something refuse an agent paired to a session (`mode_needs_instruction`).
The release of a pull request that changes rules documents ([ADR-4767](../adr/4767-rules-documents-change-alone-and-with-an-admins-release.md), `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release`) the person's own agents pass on: a local agent and the hosted orchestrator with `pr release-rules`, the hosted orchestrator also with the operation `github.release_rules`.
The hub checks itself that the person whose agent it is is an active admin of the organization the repository belongs to, for which they need no GitHub account, or an admin of that repository on GitHub, and refuses an agent that acts as a session (`mode_needs_instruction`).
`POST /v1/me/agents` is admitted and decided by
its handler (KOR-62, ADR-5003): an agent with full access confirms a further agent itself (§5.5 step 5), with or without a passkey of the account, and every other agent gets `403 forbidden`.
A `confirmed` agent may only claim.
Included,
among everything else: tasks and prompts, closing tasks, session control, the live stream, whiteboards and
notifications, every membership-log entry type (also `role`, `remove`, `rotate`, admin invitations), `CK` rotation,
credentials of every kind, every other device request, platform invitations (for inviters), monitoring, audit, usage,
passkey removal, identity bundles, the recovery code, listing and revoking agents (also itself), session end.

The orchestrator acts only through these controlled interfaces (the agent tool and the API, signed with its own key,
checked and audited by the hub); there is no side path around checks and audit (ADR-056 §4).

With ADR-563 §10.5 (AUTH-07), superseded by E-107 for an agent with full access, these refusals read: the WebAuthn ceremonies need an authenticator (a property of the
passkey method; the tool opens the browser), and `POST /v1/me/agents` needs a fresh proof of a sign-in method of the
account, which a delegated agent key never is – the same rule for every account, without a check on passkeys.
An
access key (`key.<hex>`) is not a delegated agent: it is the account's own method and has every route of a browser
session.

**Local agents and the hosted orchestrator** ([E-91](../KONZEPT.md#e-91), [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md)).
For the same user, every platform action is available alike to a locally connected agent, whatever program runs it, and to the hosted orchestrator (§11a), with the same capabilities, scope, approval requirements and results.
The connection origin alone never grants or denies a platform action, and the refusals above, as long as they are built, bind both sides alike.
Where this specification still keeps a step from one side (§11a, ADR-1528 sections 2 to 4), that is an implementation gap of ADR-1750 section 4, not an exception.

**Several orchestrators of one user** (ADR-2807, `agent_hub.orchestration`, `contracts/changes/ORCHESTRATOR-CLAIM.md`).
A user's local sessions and the hosted orchestrator have one mission and share one claim on its passes and the leads per task and per pull request.
A local session declares its name (`--as`, `AGENT_PLATFORM_LEAD`, header `Agent-Lead`), since the sessions of one computer share one agent; the hub names the hosted orchestrator `hosted` itself.
While one of them leads a task or a pull request, the request pipeline refuses every write of the others on it (`409 conflict` `led_by_other` with the holder and the end); `agent_hub.orchestration.gate` lists these writes, and a new route on a task or a pull request fails its test until it is listed.
The write's own transaction judges the lead once more under the audit lock, so a lead handed over in between refuses the write as well.
A note about a pull request (`pull.note`, ADR-2925) is none of these writes: it is a finding for the responsible task, changes nothing of the pull request and is accepted while another one leads it.
A pull request's own lead decides, without one that of its task.
The person in the web, an agent without a name and an ordinary session are never held back by a lead.
That a named agent is held back where its user is not is a defect to be opened (ADR-4749 D13).
What the hub does not see it cannot refuse: a write a local agent makes at GitHub with its own login, the sealed parameters of a GitHub operation of the hosted orchestrator's session, and the sealed text of a prompt.
There the agent's rules hold: it asks `mission lead list --pr <owner>/<name>#<n>` first.

**The passes of the hosted orchestrator** (ADR-2807, `agent_hub.orchestration.passes`, `contracts/changes/ORCHESTRATOR-PASSES.md`).
The platform starts them itself: 10 minutes after the last one while a watched task works, else 25 minutes, and at once when a watched task goes idle, asks, fails or stops.
Both begin only once the user watches at least one task: without one there is no pass, and `mission passes show` names the reason `no_watched_task`.
The schedule and the events lie in the hub's database, so a pause, a move, a release or a replaced session loses nothing; the job `orchestration.sweep` looks every 15 seconds.
Only the holder of the claim runs passes: a pass takes or renews the claim for the hosted orchestrator, and none is ordered while a local orchestrator holds it.
An event of a task another orchestrator leads wakes nobody; the next pass only reports it.
The prompt is fixed text of the platform with task IDs and event kinds.
The report that a pass was handed over renews the claim, so a late pass still starts with the whole of it.
A session the model quota suspended in a pass may go on after the claim expired and another orchestrator took it.
The pass prompt and the session's topic then have it run `mission claim take` first, which takes a free claim, and end the pass without a further write when another orchestrator holds it; the hub does not enforce that rule (ADR-2807 section 6).
A lead on a task or a pull request still refuses such a write when the hub sees its target in the clear.
It does not refuse a GitHub operation of that session, whose parameters are sealed: there only the agent's rules hold, as named above.
A used-up model quota, credit or cost bound stops the passes: `mission passes show` names the reason and the next time, and the notification of the orchestrator's task tells the user as for every task.
An event stays open meanwhile and goes with the first pass afterwards.

**The person's step confirmation** (ADR-1750 gap G1, feature `step_confirmation` of `src/agent_hub/features.json`).
It is superseded by E-107: the groups of ADR-4749 open each of these steps to the agent's own signature, and [ADR-5003](../adr/5003-the-steps-on-agents-sign-in-and-keys-are-open-to-the-full-access-agent.md) opened the first ones.
**A step an agent with full access takes itself** (ADR-5003): confirming an agent, making a session a main orchestrator with its handover, revoking an agent or all of them, removing a passkey, rotating the credential key, the owner's confirmations of a held message, mail or session and their settings (`agents.scope.FULL_ACCESS_STEPS`), confirming an organization (`trust`) and making an admin.
The agent's signed request is its proof: the signature binds the act, its target and its body, and its nonce is used once.
The route asks `agents.fullaccess.require_active_full` again in its own transaction with the agent's row locked, so an agent revoked since the request came in takes no step; the audit holds `agent.proof` with `proof: agent_key`, the person and the agent, and the person is told after the commit (`agents.steps.taken`).
An agent that acts as a session is refused them (`403 forbidden`).
**Four steps have a form of their own for the agent** (ADR-5003 section 8):
- adding a passkey (`passkey add-own`): a passkey of the agent itself, which signs in that agent and ends with it (`agents.passkeys`); the person's own passkey is still added in their browser (`passkey add` opens the page);
- a new recovery code (`recovery new`): the agent draws it at once as the code of a standby agent it confirms and claims, which ends with the agent; the person's own code stays valid, and a new one is ordered from them beside it;
- the key bundle of a passkey: the agent's step is complete at once and staged beside the one in force, until the person's browser opened and compared it at the next sign-in with that passkey (`me.bundle_stage`);
- the step confirmation: for a step of `agents.scope.AGENT_PROVEN_STEPS` the agent signs its own single-use proof over exactly its request (`stepconfirm.agent`).

While the switch is on, an active agent of an account with a passkey - a local agent and the hosted orchestrator alike - takes a step of `agents.scope.ORCHESTRATOR_EXCEPTIONS` only with the person's single-use confirmation of exactly that request.
These steps are an approval key, a deploy target, the approval of a deploy, and an act of the person on GitHub (ADR-3819).
The removal of an approval key it confirms itself with its own proof (above), and the tool does so within the same command.
Each other one is opened by the pull request of its group of ADR-4749 section 4: the act of the person on GitHub by #4990 (group C); the approval key, the deploy target and the approval of a deploy by the pull request of group B, which does not exist yet.
The first request is refused `403 confirmation_required` with `{confirmation_id, expires_at}`; the person confirms it in the web client with a fresh passkey assertion (`POST /v1/me/step-confirmations/{confirmation_id}/confirm`) or declines it; the agent's identical request (method, path with query, SHA-256 of the body) within five minutes is admitted once.
Before confirming, the person sees the step, its target and the decisive fields of its body (`fields`: the top-level booleans, integers, nulls and UUIDs, for example `allow` or `confirm`, and the defaults the handler fills in for a field the body leaves out), because for several steps the body is the decision itself.
For an act on GitHub the person sees the act whole (`act`), and the confirmation carries the request their browser signed for it, which only the hub uses.
A declined request is refused `403 forbidden` (`confirmation_declined`) until it expires; an agent paired to a session that is not the hosted orchestrator keeps the refusal of these steps.
In an account without a passkey nobody could confirm, so nothing is asked there and both a local agent and the hosted orchestrator take the step (ADR-5003).
`GET /v1/me/step-confirmations` lists the open ones for the web client and every agent of the user, and `agent-platform confirmations list|decline` reads and declines them.

## 7. Audit
Actions (new): `agent.confirm` (actor user, target agent), `agent.claim` (actor user, `agent_id` set), `agent.revoke`
(actor user); read resources `me.agents`, `agent.me`, `agent.handover`.
The details of `agent.confirm` and
`agent.claim` of a remote pairing carry `remote: true` (ADR-067).
Every row appended while a request of an agent principal is
processed carries `agent_id` (audit and read log).
The hashed row JSON contains `agent_id` only when it is set (old
hashes stay valid).
`GET /v1/orgs/{org}/audit` returns `agent_id` when set; the web client shows "by agent <name>"
(name from the user's own sealed labels, else "by agent").
An act that an agent proved with its own key ([ADR-4880](../adr/4880-a-full-access-agent-proves-an-act-with-its-own-key.md)) writes `agent.proof` for each step (`issued`, `signed`, `acted`) with `proof: agent_key`, the agent and the act; it is never recorded as a gesture of the person.

## 8. Agent tool `agent-platform` (repository `agent`)

### 8.1 State and output
State directory `$AGENT_PLATFORM_HOME` (default `~/.agent-platform`, `0700`): `agent.key` (`0600`, private keys;
on macOS kept in the login keychain as generic password `agent-platform` / `<agent id>` instead, where available –
never over ssh, where the keychain is locked or cannot ask; keys there that a session cannot read are
`state_damaged`/`keychain_unreadable`; every result naming the connected agent says where its keys are, `keys`; KOR-67),
`state.json` (`0600`: hub origin, pinned hub key ID and public key, platform root key, agent and user ID, the sealed
identity and `r`).
Keys and pairing that live only on this computer: Contradicts [E-50](../KONZEPT.md#e-50) (everything stored centrally), open in [KONZEPT part D](../KONZEPT.md#d-offen).
Files with other modes, owners or symlinks are refused (`state_damaged`).
On `key_revoked` the tool
deletes both files.
`kept/` (`0700`, its files `0600`, `agent_platform.kept`) keeps what the hub answered to the commands `task show`, `task list`, `session show` and `pr list|show|who|responsible`: the membership logs, the platform log, the sealed wraps and `GET /v1/config`.
No opened key is ever in it, a file counts only for the agent and the hub it was read for, and the directory goes with the state.
A kept membership log is the whole log while its head is the `log_head` the same command read from `GET /v1/me`; with another head the tool asks only for the entries after the kept ones.
The kept platform log never counts by its age: every command that uses it asks the hub for the entries after the kept ones, in one request, and verifies the kept and the new entries to the head the hub names.
So what the platform log says, a decertified platform device, a withdrawn platform access or a decertified user, is in these commands what the hub answers in the same command.
Who is a member and what a member may read is never taken from an older state either: a removed member, a revoked agent or a withdrawn right moves the head `GET /v1/me` names or takes the organization out of that answer, so the next command asks the hub.
Every use verifies a kept log from its first entry and every kept wrap by its signature and against the log of the same command (§8.3); what does not verify, also a kept log that is longer than the hub's or has another head at the same position, is dropped and read from the hub again.
The wraps and the configuration count for 60 s.
What these commands can show at most 60 s late is therefore only a changed configuration of the hub, such as a feature switch, and a wrap of an earlier epoch of an organization or workgroup key made since, whose events show as locked until then.
Wraps that lack the current key of a scope the user reads are read again at once.
The credential keys of the user and of an organization are never taken from kept wraps, because no log names their current epoch: a command that needs one reads the wraps from the hub.
A kept wrap never opens more than the hub's answer would, because each one is checked against the log of the same command.
A link in the place of `kept/` is refused like every other (`state_damaged`) and removed with the state, never followed.
Every other command reads all of this from the hub, and with its first write a command forgets everything it took from a kept file and reads it from the hub again.
Every command prints exactly one JSON object on stdout: `{"ok":true,…}` or
`{"ok":false,"error":"<code>","next":"<what to do>"}`; exit code 0 or 1; a top-level handler turns every unexpected
failure into `{"ok":false,"error":"internal"}` without a traceback.
No command answers `ok: true` when a part of its effect was refused (`agent_platform/refusals.py`).
A command that goes on after a refusal keeps every field of what was done and answers `ok: false` with `partly_refused`, or with `not_done` when the act asked for did not happen.
Its list `refused` holds one entry `{step, error, next}` per missing step, with `hub_error`, `status` and `reason` where the hub sent them and the place (`org_id`, `wg_id`, `task_id`).
A write the hub refused and no code of the command names becomes an entry by itself, with its method and path as the step.
What an answer shows but could not read stands the same way in `not_read` and leaves `ok: true`.
An act that waits by design (a merge request in the queue, a Ready handed to its session, a page opened for a person) is `ok: true` and names the state it reached, never the end.
`tests/platform/tool/test_refusal_guard.py` holds the writing commands to this, `tests/platform/tool/test_refusal_sources.py` the source and the list of the commands.
No output, log or error ever contains a token,
key, claim or the secret of an invitation, except the one field `invite_link` of `org invite`, which is marked
`"secret_fields":["invite_link"]` and meant only for the invitee (and of `register --remote`, meant only for the
user).
Inputs that are secrets (an invitation link) are read from stdin or the environment, never from the command
line.
A remote pairing (§5.4) that is not finished yet is kept as `pending.json` (`0600`: hub, pinned hub key,
platform root key of `/v1/config`, pairing ID, nonce, mode, kind `pair`/`register`, deadline, label, the
`reason` of `--replace` and `replacing`, the agent stored here when it started) with its private keys in the keychain item `agent-platform` / `<pairing id>` where
available, else a `0600` key file; an existing paired state stays until the new pairing completes.
Every terminal
case of `pair --wait` (success, timeout, failure) deletes both.
`replacements.jsonl` (`0600`, ADR-082 §9.14) keeps
one line `{at, replaced, agent_id, reason}` per pairing that replaced the state of this computer and per state
deleted on `key_revoked` or by `agents revoke` of this agent itself (`agent_id` null); no pairing and no deletion removes it, and it is checked like the other
files.

### 8.2 Loopback listener
Binds `127.0.0.1` on a random port only; accepts only `POST /agent-pairing` (form-encoded) with `Host: 127.0.0.1:<port>`, the own
pairing ID (constant-time comparison) and a well-formed `r`; answers anything else `404` with an empty body and no
CORS headers, without ending the wait; after one successful claim it stops.
Timeout 10 min (`pairing_timeout`, next
step: run the agent on the computer where the browser runs, forward the port, e.g. `ssh -L`, or pair with `--remote`,
§5.4).
There is no code
fallback for the loopback pairing on purpose (it would re-open the phishing path); the remote pairing (§5.4) is a
separate mode chosen explicitly, with its own countermeasures.

### 8.3 Verification
The tool trusts only what it can verify: the identity (authenticated by `k`); its own self-wraps of `CK` (signed by
the identity, W1) for credentials; membership logs verified by L1–L8 against a founder that the identity itself
created or accepted; platform devices from the platform log verified against the root key it received over the
loopback (the key compiled into the web build) or `--platform-root-key`; responses signed by the hub key pinned at
pairing.
Texts it prints (`reason`, `next`) come from fixed lists in the tool, never from the hub.

A request without an answer fails with one of two codes (`agent_platform.hub.no_answer`).
`hub_timeout`: the request went out and no complete answer came in time (the read timeout, or the deadline of the attempt after the request began to go out); the hub was reached, so the next step names a defect of the hub and not the network.
`hub_unreachable`: there was no connection, none was free on this computer, the request did not go out completely, or the connection broke.
In session mode every failure of the relay is `hub_unreachable`, because the tool cannot tell whether the request reached the hub.
Both leave the outcome of a write open, and every retry, wait and lookup of the tool treats them alike (`errors.unanswered`).

The limit of the agent's key (`429 rate_limited`, 600 a minute for every command of one agent together, 03-api.md §1)
is waited out (`agent_platform.hub`): a request the hub refuses for the rate was not processed, so the tool sends the
same body again, signed anew, after `Retry-After` (1 s without one), while its waits stay within 30 s per request; only
then is the refusal the command's failure.
The same body again is answered as a repeat when an earlier send took
effect with its answer lost (the signed client's one repeat on a reused connection, `agent_runner.sync.http`), so no
second record arises.
The community's post limit, the paced reads of `subscriptions add-many` and the writes of
`task import` (their own `RETRIES` with `retry_wait`) keep their own handling, without the tool's wait.
`task create`, `task capture`, `subscriptions add` and `subscriptions login` name, after a
failure that already wrote or may have (an answer lost or not verified, or a repeat refused for the rate:
`hub.may_have_taken_effect`), what they wrote and how to go on: `task_id` - again with `--id`, which answers an
existing task as `existing` (for `task capture` with the field values and labels the earlier attempt wrote; `task
edit` sets missing ones) -, `topic_id` (the topic `task capture --new-topic` wrote or may have, which
`topic create` and `task edit --new-topic` name as well when their write may have taken effect; the repetition takes `--topic <topic_id>` instead of `--new-topic`, after `topic create --org <org_id> --name <name>
--topic <topic_id>`, which writes the topic under that ID when its write was lost and gives an existing one the same
name again), `subscription_id`, `request_id` and `resume`, the command built from the IDs of this run
(`next` stays the fixed text of the error code).
Other writes name nothing beyond the `request_id` every device
request names when it may exist (`devicereq.submit`): a repeated `task prompt` after such a
failure may post the prompt twice, so the caller reads `task show` first.

Every result that names one task carries `url` beside its `task_id`: the absolute address of the task's page in the web client, `<origin>/o/<unique name or org_id>/t/<task_id>`, at the hub's address the tool signs in with (the hub serves the web client, `agent_platform.weblinks`).
The link carries the organization's unique name where one is set (ADR-2813) and its ID otherwise; both lead to the page.
The name comes from `GET /v1/me` (`Account.unique_name`), read at most once per command, never per row or per poll.
When the names cannot be read (a refusal, the rate limit, a hub from before the names), the link carries the ID and the command goes on.
These are the answers of every `task` command about one task, also its queue, operations, links, modes, history, watchers, work logs, pins, handling, identity, model, profile, verdicts, charges and usage, and every task row of `task list`, `task overview`, `task search`, `task children`, `task view apply` and `task import`.
So are the answers of `monitor`, `whiteboard` on a task, `session starts`, `browser`, `test`, the work VM and Mac answers of a session, `window new|open|log`, `agents list|show|rename` and `pr list|show|link|unlink|who|responsible|auto-merge`.
So are `task transitions|move`, `milestone show|link-task|unlink-task`, every row of a task in `notifications list` and `audit`, the task of a pull request of `repo overview` and every session of a task the user reads in `subscriptions usage`; `optimize adopt` names its analysis task's link as `analysis_url`.
A link between two tasks carries the other task's link as `other_url`, and a link entry of `task history` its `url` when the user reads that task.
A command that writes reads the link before its write, so a refused read writes nothing (`weblinks.first`, `weblinks.of_task`).
Two local answers name a task without it: `window url` (it only hands the link of the button to `window open`, which names it) and the host permissions of `hostgate`, which never ask the hub.
An agent gives its user this link when it reports a task, never the bare ID; the next step of `task create`, `task capture` and `task start` says so.

### 8.4 Commands

Parity (rules E-04 and E-19 of KOR-42): every action and view of the web client has a row in
`docs/platform/agent-parity.md` and its own command; `tests/platform/test_agent_parity.py` reads the web client's
source, the hub's registered routes and the tool's parser of the same checkout and fails when a screen, settings
section or route of the web client has no row, when a route the browser calls has no `done` row (or only `n/a` and
`pending` rows with their reason), when a `done` row names a command the tool lacks, or when a command has no example
in the agent guide.
A command counts only with the same effect as the action in the web client (E-107); the guards of [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 3 prove the effect, this test proves only that the command exists.
`agent-platform api <METHOD> <path> [--body <json>|-]` sends any signed request and prints the
verified answer; it is a fallback, not the way for any action of the web client.
One row per command group (the
commands and options as `agent-platform <group> --help` lists them):

- Command: `pair --hub <url> [--name] [--host] [--no-browser] [--message <text>|-] [--replace --reason <text>]`
  - Effect: §5.1; `--message` puts the request message (§3) into the link as `t` (`-`: stdin); opens the link through a redirect file, never as a program argument (`--no-browser`: prints it on stderr, also for a sandboxed browser that cannot read the state directory); prints the link it opened; waits for the claim (10 min);
    the user's approval adds the agent next to the user's other orchestrators and revokes none of them (ADR-432).
    On a computer whose state directory holds a pairing (`state.json`, also a damaged one) it refuses before anything reaches the hub (`already_paired` with its `agent_id`) unless `--replace` comes with `--reason` (one line, 1-200 characters;
    either alone: `invalid_argument` `replace_reason`): the reason opens the request message ("Replaces the agent paired on this computer: <reason>", then ` | ` and the `--message`;
    a sum longer than the 500 characters of the message is `invalid_argument` `replace_reason` as well), and once the new state is stored the tool holds only it (the earlier agent stays active until it is revoked) and appends `{at, replaced, agent_id, reason}` to `replacements.jsonl` (`0600`, never deleted by a pairing; ADR-082 §9.14)
- Command: `register --display-name <name> [--name] [--host] [--message <text>|-] [--replace --reason <text>]` (invitation link on stdin or `AGENT_PLATFORM_INVITE`)
  - Effect: §5.2; waits like `pair`; never prints the link; `--message -` reads stdin only when the link comes from `AGENT_PLATFORM_INVITE` (`invalid_argument` otherwise); refuses on a paired computer like `pair` (`already_paired`)
- Command: `pair --hub <url> --remote [--name] [--host] [--replace-pending] [--message <text>|-] [--replace --reason <text>]`
  - Effect: §5.4; refuses while a pending pairing exists (`pairing_pending`) unless `--replace-pending`, and on a paired computer like `pair` (`already_paired`; the reason is kept in `pending.json` for the journal); returns at once `{"state":"waiting","connect_link","code","expires_at"}`; never falls back from or to loopback (`hub_too_old` when the hub does not echo `remote` and a nonce)
- Command: `register --own-account --display-name <name> [--name] [--host] [--platform-root-key] [--replace --reason <text>]` (invitation link on stdin or `AGENT_PLATFORM_INVITE`)
  - Effect: §5.5: an account of this agent alone, no person, no browser; returns at once like `register` plus the organization and `recovery_code` (`secret_fields`); refuses on a paired computer like `pair` (`already_paired`) unless it resumes its own unfinished registration
- Command: `recover --hub <url> [--name] [--host] [--platform-root-key] [--replace --reason <text>]` (recovery code on stdin or `AGENT_PLATFORM_RECOVERY_CODE`)
  - Effect: §5.5 step 4: this computer's agent becomes the main orchestrator of an account without a passkey (the previous one is revoked); prints the new recovery code once (`secret_fields`);
    an account with a passkey: a further agent, the code stays; the code of a standby agent: this computer becomes that agent (ADR-5003); unknown code, or one whose standby agent ended: `invalid_argument` with `reason: recovery_code_unknown`; refuses on a paired computer like `pair` (`already_paired`)
- Command: `register --remote --display-name <name> [--name] [--host] [--replace-pending] [--message <text>|-] [--replace --reason <text>]`
  - Effect: §5.4 step 6 with the invitation: returns `invite_link` (`<origin>/invite#<code>&p=…&f=…&m=remote&a=…&h=…[&t=…]&u=…`, listed in `secret_fields`), the code and the deadline; refuses on a paired computer like `pair` (`already_paired`; the reason is kept in `pending.json` for the journal)
- Command: `pair --wait [--return-code <code>] [--timeout <s>]`
  - Effect: the pending remote pairing (`no_pending_pairing`; a second `--wait` at the same time: `pairing_busy`).
    Without `--return-code`: polls every 2 s for at most `--timeout` (default 120, max 600) and returns `"state":"waiting"` or `"state":"confirmed"` (next: ask the user for the code the page shows).
    With `--return-code`: fetches and opens the handover, checks the code, only then claims, stores the state and returns like `pair`; a pairing started without `--replace` that finds a pairing stored here meanwhile (the person confirmed it; the agent stored before stays active until it is revoked, ADR-432) is stored and journaled with a fixed reason (ADR-082 §9.14).
    Expired: `pairing_timeout`; a handover that does not open or a wrong code: `pairing_failed`
- Command: `status [--steps]`
  - Effect: hub, agent, user, organizations, credentials (kind, version), devices.
    Every own subscription of every provider is a row with its `id`, also one the hub does not list yet: `token_kind`, `expires_at`, `email` and `use` (whom it serves; `own_sessions` until its owner chose).
    A subscription's body counts only when the contract of its signed kind allows it, else the four are null, as when the record does not open; `credentials list` names such a record `unverifiable` with `params_invalid`, `diagnose` `<family>_unreadable`.
    A field that no kind's contract names, one a later version added, is passed over by the three commands, also inside `use` and `mailbox`; one of another kind's contract is not (ADR-1892).
    The own mailbox may be any body of `contracts/credentials/mailbox.json`, for every kind: `subscriptions add-many` could store such ones before.
    `subscriptions list`, `subscriptions org` and `subscriptions mailbox --from-kas` read a login by the same rule, and `credentials rotate` opens a primary one by it and seals it again unchanged.
    `email` is the address the login's token names, else the one its record keeps (`address_fallback` when the token cannot be decoded), else the one the hub stores sealed for its owner, null without any; `token_kind`, `origin` in `credentials list`, is `pasted_token` for a login whose record does not say where it comes from.
    `--steps` lists the tasks assigned to the user across all their organizations instead, the most urgent and oldest first (ADR-2911)
- Command: `mailbox signin [--id <mailbox_id>] [--provider microsoft|google] [--client-id] [--client-secret-stdin] [--authorize-url --token-url --scope] [--name --email --imap-host --imap-port --imap-user --purpose --wg]` **(ADR-904 S2c)**
  - Effect: the owner's one-time sign-in of a mailbox whose provider allows only its own sign-in (`agent_platform.mailsignin`): OAuth 2.0 authorization code with PKCE (`S256`) through a loopback redirect without a path (RFC 8252): `http://localhost:<free port>` for `--provider microsoft` (Entra ignores the port only of `localhost`;
    the listener answers on `127.0.0.1` and `::1`), `http://127.0.0.1:<free port>` for Google and any other provider; the listener is the pairing's (`pairing.serve_loopback`, loopback only, every connection bounded by the time left); the provider's page opened like `pair` (`AGENT_PLATFORM_BROWSER`) and printed on stderr, at most 300 s;
    the preset is stored as `oauth.provider`, so `--id` alone signs in again with its parameters and redirect; the mailbox of the automatic login cannot be signed in so (`invalid_argument` `primary_mailbox`), and a provider mailbox is written with `login: false` (never primary); the code exchanged at the token address (30 s);
    the refresh token, the owner's client ID (and secret, from stdin only) and the addresses sealed as `oauth` into a new mailbox (`--name`, `--email`, `--imap-host` or the provider's) or into the mailbox `--id` in place of its password, under the user's `CK` like every mailbox write.
    The owner registers the client at the provider; the platform has none.
    `--provider` fills the public endpoints, IMAP host, scope and the provider's offline parameters; with `--id` the stored client and addresses are used.
    Failures: `invalid_argument` `sign_in_options`, `sign_in_failed` with `reason` `timeout`, `denied`, `state`, `token_refused`, `no_refresh_token`, `unreachable`; nothing is stored then.
    `mailbox list` names `sign_in` (`password`|`provider`), `mailbox check` refuses such a mailbox (`invalid_argument` `provider_sign_in`)
- Command: `claude connect`
  - Effect: read the local Claude Code login (§8.5) and store it as `login_token`
    The record carries the address of its account (`email`): the one the provider's profile endpoint names for the token, else that of the local login (`oauthAccount.emailAddress` of `.claude.json`) when the endpoint refused the token or names the same account; the result names it (`email`).
    When neither names one, nothing is stored (`invalid_argument` `login_unnamed`; ADR-1892 §6e).
    The result names the record that holds the login (`subscription_id`), whom it serves (`use`) and as `next` the command that changes that: `agent-platform subscriptions use --id <id> --org <org_id>`; so do `claude sync` and `claude setup-token`.
    When the stored login replaced one that renewed itself, the result says so with `replaced` `oauth_login`, from the body that write replaced; the record does not renew itself any more (ADR-1882).
- Command: `claude sync`
  - Effect: store the local token again when it changed; never replaces a `setup_token` record (unless `--replace`); retries a `409 version_conflict` once on the new version
    An unchanged token is written once more while the stored record has no address and the local login knows one, and only when the profile endpoint names the account and its address, or names the account while the hub keeps an address beside a further record.
    Otherwise the answer is `unchanged`, for `connect` as well, so there is never a write per round and the address of the local login alone is never added; a record stored without one gets it on the next sync
    A user without a primary record may hold the login in a record whose use they chose (ADR-1882): `connect`, `sync`, `setup-token` and `credentials set-subscription` of either program then write into the own record of the same token, else of the same address and account ID, else of the same address alone, by its ID.
    The address alone counts only while every record it finds names the same account ID, or none, and has the same use; where exactly one side names an account ID, only for a record that serves neither the pool nor an organization.
    While the account of an own record is not known (it does not open, or nothing names its address), the address alone never decides for a record that serves the pool or an organization.
    Else no further record is written, so the login reaches nobody whose record did not hold it: `connect`, `setup-token` and `credentials set-subscription` store it as the primary one, `sync` stores nothing.
    `sync` keeps the `login_token` up to date: of several records of the address with different uses it still writes into the one that holds a `login_token` when that is the only one, or when all that hold one have the same use, under the rules above.
    Without such a record `sync` answers `own_ambiguous`.
    Into a released record that holds a `login_token` `sync` also writes by the address alone beside a record that opens, holds another kind of login and has no known address; only one that does not open, or a `login_token` without a known address, holds that write back.
    The address finds a record only when it is proven to be the one of this very token: the provider named the account and the address for it, the token names the address itself, or the person typed it with the token (`--email`).
    The address of the local login is no proof, because the keychain may hold the login of another account; without a proof only the same token, or the account ID the token names, finds a record, whomever that one serves.
    `sync` then stores nothing while the user has further records and no primary one (`own_unproven`), and `waiting` names those of the local address whose `login_token` it would renew; `connect` stores the login as the primary one.
    The same token in a record whose address nothing names is not written while the provider refuses it or names the account without an address (`unchanged`).
    `connect` and `sync` write a login token into every record of the address that holds a `login_token` and has the same use, each only in the state that was compared.
    The answer names the further ones in `renewed`, and in `waiting` those that changed meanwhile or were refused, which the next `sync` writes; a record its owner logged out stays out beside another one.
    The hub refuses an account twice for a primary record alone; `setup-token` and `credentials set-subscription` write one record.
    Its name, note, use and mailbox stay; `connect` and `sync` keep a record that is no `login_token` as above (`setup_token_kept`), and `setup-token` and `credentials set-subscription` replace the login of the record they find without `--replace`.
    When the use of that record leaves the own sessions out, every answer about it has `own_sessions` `false`, and `next` names the login that serves them (`claude login` or `program login`) before the command of the use.
    A record that names no address gets one with the login (ADR-1892 §6e): the address the provider or the token itself named, else the one the hub keeps beside the record, else the one the person typed, and never the local login's.
    Before the login is stored no current address the hub keeps is written over: only the missing ones and those of an older epoch are added with the kept address (`PUT /v1/subscriptions/{id}/addresses`, at most 50 in one request), and a refusal there leaves the record as it was.
    Another address than the kept one goes with the write of the login itself, so a refused login changes no stored address.
    `sync` writes an unchanged token for that by the rule above; when that write gets no verified address, the answer `unchanged` still names the record, whom it serves and `next`.
    A write by the kind, one that brings another address and a move back to a person bring the first 50 themselves, and the others follow right after it.
    An organization that did not get it then - a refused request, also after a rename or a re-seal in between, a missing member key, a log that cannot be read - is compared with what the hub names due of the record.
    This holds for every number of organizations; a write that named every one asks nothing more.
    It holds as well for one the step before the login had to leave out, when the write itself names no address.
    The organizations are read before the write, and whatever fails after it - a log, a key, a refused request - ends in this comparison, never as an ordinary failure; when the hub does not say what is due, every one left out counts as due.
    What is still due is `hub_refused` with `addresses_incomplete`; a record that is gone, or whose later write stored them, is complete.
    The list `addresses_incomplete` has one entry per subscription and cause, with its `id`, its `orgs` and the `cause`: `no_key` for a missing member key, else the code of the log, of the address or of the refused request.
    The change is stored all the same, and the refusal names the fields of its result: a `logout` its `status` and `revoke_at`, `claude connect`, `sync`, `setup-token` and `credentials set-subscription` `stored`, `subscription_id`, `version`, `email`, `use` or `own_sessions`, and `replaced`.
    A move back moves the other subscriptions first; its refusal names in `addresses_incomplete` those concerned, in `moved` the ones that moved and in `failed` the items that ended failed with their reason.
    The hub's state of an item counts: one another transfer moved before a late failure is reported is moved, never failed.
    When the user left an organization or its epoch was raised just before a record is replaced, organizations and keys are read again and the addresses sent once more.
    Only the record in the state that was compared is written (`expected_sig`); when it changed or went meanwhile, the own records are compared again, three times at most, then `hub_refused` with `version_conflict`.
    A hub that does not know `expected_sig` stores nothing over a stored record (`hub_refused` with `signature_hub_outdated`), by its ID as by its kind, and so for every change of a subscription (`rename`, `note`, `use`, `mailbox`, `logout`): the hub must be updated first.
    Such a change is repeated once after `version_conflict`, and only over a later version of the record it opened first: a higher version with the same login, or with the same address and no two different accounts.
    Any other record under the ID may be one deleted and created again: the change ends as `hub_refused` with `subscription_replaced`, and nothing is written into it.
    The same holds for the one repetition of a login stored by its kind (`claude connect`, `sync`, `setup-token`, `credentials set-subscription`); a record that did not open is repeated only over the same state.
    A new version of a subscription is signed at the own time, but never before the `ts` of the version it replaces, by every command that seals one: a login, a change, a move, the rotation of a credential key and the re-seal after it.
    A device refuses what was signed before the login that was stored again, so after a version of a clock that ran ahead a withdrawn release would else never reach it; a new record has the own time, as every record of another kind.
    A first login, over no stored record, names no signature and is stored there as before.
    A record that names no address is known by the one the hub keeps beside it, as long as its signature is the same before and after that one is read; of several that may take the login the one of the same kind of login is written, a full login only without another one, and among equal ones the one that serves nobody else.
    The own records are those the hub lists and those only `own_addresses` names (a record before its first measurement, or one whose account nobody names).
    Only the same token settles that nothing is stored before the provider is asked for the account; an address is compared after it, because the local login's may be the one of another account.
    When none holds the login and the account of an own record is not known (it does not open, or nothing names its address), `sync` stores nothing (`own_unreadable`); `connect` and `setup-token` store a new record then.
    That answer names by their IDs in `unknown` the records that hold the login back and in `waiting` the released ones of the address whose `login_token` it would renew (empty without one).
- Command: `claude watch [--interval 300]`, `claude service install|remove`
  - Effect: `sync` in a loop; a user-level launchd agent / systemd user unit running `watch`.
    It asks the provider for the account once per token and again after an hour, and says once on stderr that the login waits for an own record of an unknown account (`own_unreadable`) or because its address leaves open which own record holds it (`own_ambiguous`)
    It says the same once while nothing proves whose login it is (`own_unproven`): it names the record that waits, that the provider is asked again every hour, and the new sign-in to Claude Code that helps when this stays
    For `own_unreadable` it names the IDs of `unknown` and `waiting` with `subscriptions login --id` and `subscriptions remove --id` for each of `unknown`, and says so again when they change; it advises `claude connect` only while no released record waits, because `sync` would leave that one stale after it
    A login that is stored while its address is still due (`addresses_incomplete`) counts as stored, and stderr says that only addresses are due
- Command: `claude setup-token --email`
  - Effect: run `claude setup-token` locally (browser approval only), store as `setup_token`
    A setup token names no account at the profile endpoint, so the user names its address: without `--email` the command is `invalid_argument` `email_required` before the program starts, and the record carries that address (ADR-1892 §6e)
- Command: `subscriptions list|add|login|rename|note|use|logout|remove`, `subscriptions add [--mailbox-host --mailbox-port --mailbox-user --mailbox-email --mailbox-password-stdin] [--org …] [--register-name --birth-date --consent …]`, `subscriptions add-many --file F|-`, `subscriptions mailbox --id (… | --clear | --check)`,
  `subscriptions mailbox --from-kas (--id | --all-missing) [--dry-run] [--org] [--device] [--wait]`, `subscriptions check --request [--out FILE] [--click X,Y | --relay]`, `subscriptions usage [--period five_hour|week|range] [--since] [--until] [--subscription] [--session] [--task]`, `subscriptions summary [--fable] [--sort name|least-free|usable-again]`,
  `subscriptions history [--range 1h|5h|24h|7d|30d|90d] [--fable] [--preview]` (it prints the course of every subscription, which it orders and fetches as `subscriptions summary` does, SUB-SUMMARY-ORDER, with `note` while the hub still prepares it, SUB-COURSE-PREPARED;
  an older hub sends the course in pages, which the tool still follows, and one that starts it again more than three times in a row ends as `hub_refused` with `course_changing`;
  `list`, `summary` and `history` end as `hub_refused` with `summary_waiting` when the hub has not made the figures within a minute),
  `subscriptions hours [--range 1h|5h|24h|7d|30d|90d] [--minute 0..55]`, `subscriptions workspace-hours --org O [--range 1h|5h|24h|7d|30d|90d] [--minute 0..55]` (the whole workspace per hour, per person and per access kind, the hub's sums;
  ADR-896 §8) (SUB-HOURS: the tokens per hour of the local clock as the hub sums them, the bar chart of "My subscriptions";
  both order their figures and fetch them, SUB-HOURS-ORDER, end as `hub_refused` with `hours_waiting` when the hub has not made them within a minute, and have a `note` while tokens of older hours may be missing, SUB-HOURS-PREPARED),
  `subscriptions limits --id ID [--cursor C]` (SUB-LIMITS: the history of the limits of an own subscription as the hub names them, newest first, 50 a page, `next` the command of the next page)
  - Effect: further subscriptions of both providers logged in on a platform device (ADR-090, ADR-092, ADR-1882).
    `subscriptions list` lists the subscriptions of both agent programs: every entry of `subscriptions` and of `shared[].subscriptions` names its `provider` (`claude` or `openai`, `null` for a shared one of an older hub), and `providers` beside each of these lists counts exactly its entries per provider;
    `summary_counts` says what the counts of `summary` are, which hold a category of the page and not one of the lists; `subscriptions org` names both fields too (ADR-1882 as amended on 2026-12-27).
    Every command and option below takes a subscription of either program (ADR-1882 as amended on 2026-12-27): `add --program` and `"program": true` in an entry of `add-many` add a ChatGPT subscription;
    `subscriptions login --request <id> [--wait]` follows the login of either program, and `--code` sends the first program's code from stdin (`invalid_argument` `login_code` for the second one's, whose person enters the shown code at the provider);
    the options of a second-program login need a device of the purpose `program_parallel`, with `--vnc` `program_screen` (`no_device` otherwise);
    its login by hand names its account itself, so `email` without an automatic login is `invalid_argument` `email` in `add`, `add-many` and `login --id`, before anything is sent;
    an automatic login of the second program is sent with `extended`, also `program login --mode automatic`, so a check for humans waits for the person (`verify` with `next`);
    No subscription is stored without its account's address (ADR-1892 §6e): every write that creates, uploads, moves or newly releases a record brings it sealed for the owner (`address`) and for the organizations whose members see the record (`addresses`).
    No record exists before its login completed: `add` and `add-many` send `claude.login` or `program.login` with everything the record is to hold (`name`, `note`, `mailbox`), and the device stores it with the address the login itself names; a login that fails leaves nothing behind.
    The use of `--org` (`orgs`) is set once the login is done (`use` in the result); while it still runs, or when that write failed (`use_failed` with its error, and `partly_refused` with the step `use`), `then` names the command that sets it (`subscriptions use --id … --org …`).
    `use` of a record from before whose account nobody names is `invalid_argument` `address_unknown` (a login stores it), and a transfer's item of such a record fails with `address_unknown`.
    A required organization whose current member key the caller does not hold is `hub_refused` `address_key_missing` with its `org_id`, and the hub's refusal of a write without an address is `hub_refused` `address_required`; each has its own next step.
    `claude login` in the mode `manual` and `credentials set-subscription` with a token that names no address need `--email` the same way.
    `credentials set-subscription --family claude --email <address>` stores a long-lived token of `claude setup-token` from stdin as `claude setup-token` itself does; such a token names no address, so `--email` is always required, and no expiry, so `--expires-at` is refused (`invalid_argument` `token_expiry`).
    `credentials set-subscription` of either program answers like `claude connect`: it names the record, whom it serves, `next`, and with `replaced` that the token took the place of a login that renewed itself.
    KOR-73 (ADR-100), only with a device that announced `subscriptions.parallel`: a subscription with its own mailbox or a registration, and every entry of `add-many`, is logged in with the plaintext `slot` = its ID, so several logins run side by side; a failure of the login's send after which it may exist all the same (its answer lost or not verified, or a repeat refused for the rate;
    `hub.may_have_taken_effect`) names the login's `request_id` and `resume` `subscriptions check --request` (`not_found` when it was not sent);
    after the login was sent, a failure while the login still runs (also a failed `vnc.open` of `--vnc`) names `subscription_id`, the login's `request_id` and `resume` `subscriptions check --request`, a failed login of an existing record (`login --id`) `subscription_id` and `resume` `subscriptions login --id`, and a failed login of a new one nothing, as nothing is left behind;
    so a caller goes on instead of adding a second subscription (§8.3); every root says `extended: true`; `add-many` checks every entry, starts all logins, then follows them (one result per subscription, each with its `provider`, `claude` or `openai`);
    `check` writes the newest picture of a check for humans (`verify`) and sends a **person's** click (only when the tool signs as the user, else `invalid_argument` `human_only`) or `relay`;
    while the login waits for free memory on its device, the step is `queued` with its `place` and `since` (`waits` of `GET /v1/device-requests/{id}`, 03-api.md §4.10);
    `mailbox --check` sends `mailbox.check {subscription_id}`.
    `mailbox --from-kas` (only the user's own identity, else `invalid_argument` `owner_only`, and never in a session;
    the KAS login of `credentials set-kas`, else `invalid_argument` `kas_missing`, on the organization's path `org_kas_login_missing`;
    `--org` without `--from-kas` is `invalid_argument` `kas_org_option`, and `--org` while `org_kas` or `org_subscriptions` is off `hub_refused` `org_kas_off`) takes the own mailbox of further subscriptions without one over from the KAS account of the mail provider (its public SOAP API `KasAuth`/`KasApi`, `agent_platform.kas`).
    The hub's organization KAS login is on exactly while its switches `org_kas` and `org_subscriptions` are both on; with either off everything is as with `org_kas` off.
    With it on (ADR-418 as amended on 2026-12-23) the KAS login and the subscriptions are the organization's (`--org`, else the only team organization the caller joined by its own act, as for `credentials set-kas`), for every active admin alike; a further subscription of the user's own is no candidate then (`--id` of one: `invalid_argument` `kas_not_org`), its mailbox still counts as in use:
    `get_mailaccounts`, an exact match of the subscription's address ignoring case (none: `unchanged` `no_match`; two mail accounts: `ambiguous`; a mail account that carries the address of a stored own mailbox: `in_use`; one mail account that two named subscriptions match: `shared` for both;
    while a subscription or mailbox record does not open, every match is `records_unverifiable` and `unverifiable` names those records;
    the subscriptions among them stand with their `provider` in `unverifiable_subscriptions` (`{id, provider}`), also one without a row in the answer; a mail account whose `webmail_autologin` the list does not name: `autologin_unknown`; a subscription this version shows but cannot write, because a later one added a field: `shown_only`), with `--dry-run` only the plan;
    otherwise, one subscription at a time after the provider's `KasFloodDelay`, a new random password set with `update_mailaccount` (login, password and the unchanged `webmail_autologin` only - it **replaces the mailbox password at the provider**), the own mailbox stored (IMAP host `<KAS login>.kasserver.com`, port 993, the mail account's login) and `mailbox.check`;
    one result per subscription (`unchanged`, `planned`, `set_checked`, `failed` with its reason), any `failed` ends as `kas_incomplete`, a refused KAS login before any change as `kas_refused`;
    on the organization's path a subscription that is no candidate any more right before the provider's password changes - another owner, an own mailbox, or another address than the matched one, ignoring case - is `unchanged` `candidate_changed` (nothing sent);
    one that changed owner, got a mailbox or names another address after it is `failed` `store_failed` with `password_replaced` true (`error` `hub_refused`, `error_reason` `owner_changed`, `mailbox_present` or `address_changed`);
    a second read the hub refuses or does not answer is `failed` `reread_failed` (`error` its code, `password_replaced` false, nothing sent) for that subscription alone, and the next one goes on;
    on the organization's path a run (not the dry run) chooses its device, then reserves the organization's KAS login before it reads the subscriptions, the mailboxes in use and the mail accounts, and holds it to its end, also after a refusal or a failure (the field `takeover` `{by, run, until}` of the organization's `kas` record, written with its versioned `PUT`);
    a live reservation of another run refuses the command before anything reaches the provider (`hub_refused` `kas_takeover_running` with `until`);
    it lasts thirty minutes and is taken over once its `until` passed; before every subscription the run reads the record again and requires its own reservation, which it extends once less than twenty-five minutes are left (only the first write creates one);
    a record without the run's reservation - deleted, stored anew, or taken over by another run after it ran out - is a lost reservation: no further subscription is taken over and every one left is `failed` `takeover_lost`, `password_replaced` false;
    a read or renewal of the reservation that fails itself (the hub refuses or does not answer, the record does not open) stops the run the same way: every one left is `failed` `reservation_check_failed` (`error`, `hub_error`, `error_reason` as given, `password_replaced` false), the ones before keep their results, and the run ends as `kas_incomplete`;
    the provider is called with the login of the body the reservation was written into, never with one read before it.
    The mailbox password is read from stdin (or the `add-many` file), never printed; `list` shows the mailbox's address only; `add`/`login --vnc` (ADR-106, only with a device that announced `vnc`): when the device answers `needs_human` with `vnc_available`, the tool opens the screen by VNC itself (`vnc`) and then follows the login again.
    KOR-75 (ADR-103): `usage` gives tokens, sessions and the estimated share of the quota per person and subscription (`GET /v1/me/subscriptions/usage`; the owner sees everybody, a member of a workspace everybody of the member's organizations on the workspace's subscriptions with the total and their names, ADR-896, rule E-75;
    everybody else their own use) and per person every session (`by_session`: session and task ID, first and last use, requests and tokens, the task's `title` where the user reads its workgroup, else null; ADR-103 §5), listed with `--subscription` (that subscription alone), `--session` or `--task`, else null (ADR-103 §8);
    a chosen span (`--period range`) is ordered and fetched (ADR-103 §9, SUB-USAGE-ORDER): the tool asks again for about a minute, then it ends with `hub_refused`, `reason` `usage_waiting`;
    an own subscription that does not verify carries `status` `unverifiable`, its `code` and `next` as in `list` (ADR-082 §9.14).
    SUB-SUMMARY (ADR-091 §3e): `summary` prints the figures of "My subscriptions" exactly as the hub computes them for the page (`GET /v1/me/subscriptions/summary`;
    the query names no record and no key of a name): per category one line as the page shows it (number of subscriptions, "usable now: x of y", "net x% free", the next release, when it is 50, 75 and 100 % free again, and - as the sentence below the page's chart - the subscriptions that do not recover without an action, per reason:
    "not recovering without an action (left out of the preview): 3 refused by the provider (a new login), 1 not usable without a known end"; `free_again` and `not_recovering` give both as data, the hub's milestones and `held`, ADR-091 §3d) and every subscription with its figure, usable or not and when, its windows;
    `--sort` as "Sort by" of the page's full list `/subscriptions/all` (until [ADR-796](../adr/796-calm-pages.md) the control "Sorted by" of "My subscriptions"; `name` the default, `least-free` and `usable-again` the hub's orders); `list` carries the same lines (`summary`); an agent answers "how much is left" with `summary`, never with a figure of its own.
    In that line each subscription behind a reason is named as in `accounts` (by its address), in the hub's order, for example "3 refused by the provider (a new login: seat-a, seat-b, seat-c), 1 not usable without a known end (seat-d)".
    These names and the `next` below are the tool's own: the page's sentence below the chart gives the count per reason, a written exception of [agent-parity.md](../agent-parity.md) (`subscriptions-summary`, `subscriptions-preview`); every figure stays the page's.
    Every subscription of `accounts`, `not_recovering` and `owner_requests`, and of `held` of `history --preview`, names its `provider` as the hub's item of it does (`null`: the hub and the list name none; ADR-1882 as amended on 2026-12-27).
    Each item of `not_recovering` is `{reason, count, subscriptions: [{id, provider, name, next?}]}` with `id` the hub's key; from a hub that sends no keys in `held` the item has no `subscriptions` and the line names no subscription.
    A category has a line of the preview per provider (while the hub has `multi_agent` on, the second agent program's own login has its own); `preview_lines` gives each as `{provider, name, free_again, not_recovering}`.
    With several lines `free_again` and `not_recovering` of the category hold every line's items, each with its `provider`, and the category's line names the provider before what is its own ("ChatGPT: not recovering without an action ..."); with one line they are that line's, as before.
    `next` is the command that logs the subscription in again (`agent-platform subscriptions login --id <id>`), exactly when the entry of that record in `list` has that command as `next`: never for one the platform renews (`renewing`) or one of another owner.
    From a hub that sends `owner_requests` (SUB-REFUSED) `summary` gives it as `owner_requests: {count, subscriptions: [{id, provider, name, next?}]}` – the hub's `count` as it is and each key named as in `not_recovering`, in the hub's order – and ends `lines` with "Action needed: 2 (seat-a, Team)", "Action needed: 0" when none asks; `list` carries that line in `summary` as well.
    From an older hub there is neither, and a malformed `owner_requests` is `response_invalid`.
    The page's figure "Action needed" counts the rows of the page whose key the hub names, the tool prints the hub's `count`: a written exception of [agent-parity.md](../agent-parity.md) (`subscriptions-summary`).
    While the hub names `urgency_holds` (ADR-1148 §7, switch `urgency_quota_pause` of `src/agent_hub/features.json`), `summary` also gives `urgency_holds` (`agent_platform.urgencyhold`): the thresholds and per organization that holds a task now in the workgroups the caller reads, by ID in the hub's order (the most held first), how many of those tasks the urgency rule holds (`held`),
    the organization's figure of each variant (`general`, `fable`, and `openai` for the ChatGPT subscriptions unless the hub is older: a plain number from 0 to 100, null without one)
    and its `line` ("Paused by urgency in organization <ID>: 2 tasks held now in the workgroups you read (pauses low below 10%, normal below 6%, high below 3%, urgent never); net free: Claude 4.5%, Claude for Fable 3.1%, ChatGPT 12%").
    An organization out of the hub's shape is left out; without the field, or with malformed thresholds, nothing of it is given.
    `history` gives the hub's course of "net x% free" per category and provider over the range, one point per step and `null` where nothing was measured (ADR-091 §3c), with `--preview` the next 7 days (§3d): per line its points, its milestones and `held`, the subscriptions that do not recover without an action per reason (`blocked`, `unknown_release`; none from a hub that names none).
    The items of that `held` have the form of the items of `not_recovering` of `summary`.
    ADR-703: `list` also gives, under `shared`, every subscription of another owner the user's sessions may use (its address, use, reading, state, the user's own use per running window and the tasks the user reads, `tasks_truncated` when the hub's bound of 100 sessions cut them), grouped by the organization it is usable through (ADR-754:
    `{org_id, org, subscriptions}`, the first organization its use names, ordered by organization ID, the operator's pool last with `org_id` null;
    each subscription once), each with `owner_id` (a member's user ID, the organization's ID for one it owns, `null` for one only the pool makes usable);
    `usage` and `session show`/`task usage` give every further subscription of another owner its address and leave the field `owner_id` out (ADR-703 §6, also one the list does not hold;
    another person's primary one keeps its `owner_id`), and `summary` and `history` count them in `workspace` as the hub's summary does (`shared` true); `list` names every one, never cut (ADR-788 §2 l).
    Owner order of 2026-12-23 (ADR-1892 §6c, `agent_platform/subaddresses.py`, the rule of the web): every subscription of `list`, `summary`, `usage`, `session show` and `task usage` carries `title`, its e-mail address, never an owner's member name;
    the address of an own one, whatever its provider, comes from its opened record, another owner's from the address the hub returns with its row (sealed in the record's addresses for one of the user's organizations, opened with that organization's member key);
    no other text stands in for an address: one that does not verify or open here, or that left the list, has its record ID as `title`, and its `status` says what is wrong with it.
    A record from before whose account nobody names is in no list of the hub once its device reported it (ADR-1892 §6e), and no answer names a need of it; until then it has its ID as `title`, the status `login_needed` and as `next` the command that logs it in, which stores the address.
    `address_fallback` stands beside the address of a login of the second program whose token cannot be decoded, so that the address is the one its record keeps; it names the reason (`token_unreadable`), never a part of the token, and a logged-out login, which has no token, carries none.
    Every subscription row of `summary`, of its `not_recovering` and `owner_requests` and of the `held` of `history --preview` carries the same `title` and `address_fallback`, beside `name`, the same text as `title` for earlier readers; a line that names such a login puts `[address_fallback: token_unreadable]` behind its name, also in `summary` of `list`.
    Every one of these commands reads the one list of both providers (`list=one`, PR-3381, `agent_platform/sublist.py`): each entry has the same fields, names its `provider`, and is taken by its `--id` whatever that is; `mailbox` takes a subscription of either provider, the user's primary one included (ADR-1882 as amended on 2026-12-29).
    `use` takes every own one of either provider, the primary one too, which is one like any other after it (ADR-1882 as amended on 2026-12-28); a hub from before that refuses it while a device renews the login (`hub_refused`, `renewal_running`), and then nothing changes.
    A hub from before that form refuses the parameter, and the tool asks once more without it; a field that hub does not send is null or left out as before.
    What the user's own login of the second provider needs is then read from the summary, where such a hub names it; when that fails, its status is `unchecked` with the `code`, never `logged_in`, and `list` comes back with `summary` null and the reason in `summary_code`.
    Only `list`, which shows that status, waits for that summary; a command that takes names, addresses or mailboxes from the list does not.
    That login stands in the order by the time the hub stored it, which such a hub names in `GET /v1/me/credentials`; only when that cannot be read, or for an organization's record listed without a time, by the time it was signed.
    Such a hub removes that login only by its kind, whichever one is there, so `remove` refuses it (`hub_refused` `removal_hub_outdated`) and removes nothing; `logout` is refused with `signature_hub_outdated`, as every change of a stored record there.
- Command: `subscriptions org --org`, `subscriptions transfer --org (--id [--dry-run | --back] | --domain [--dry-run] | --program [--dry-run] | --job [--back])`, `subscriptions org-rotate --org`, `subscriptions addresses [--org]` (ADR-1892)
  - Effect: `org` lists the organization's subscriptions opened with its credential key from one request (`?records=sealed`, never a read per row), in one list `subscriptions` of both providers, newest change first, and `rotation_due` (PR-3381; until then those of the second provider stood apart in `program_subscriptions`);
    each entry names its `provider`, is opened with the organization's key and carries `title` (the address of its login, else its ID), its `status` (`login_needed` without a known address), `name` and `note`, and `primary`, `state`, `need` and `failure` (why its newest measurement gave no reading) as the hub names them, never its body;
    `address_fallback` (above) also stands in an entry of `written` or `skipped` of `addresses`, in the answer of `logout`, and beside `same_account_as`, `same_account` and `same_account_login` when the kept address of either login decided the comparison;
    when such an address decided that no login of the organization is of the same account, it stands in the dry run's entry and the answer or a failure of the job of `transfer --program`, and in the result of a login of the organization;
    `unchecked`, only while there are any, names the IDs of the subscriptions whose signature the hub has not checked yet, so it does not say whether they wait for a login; the hub makes the checks right after the answer (ADR-1882, "Built: a limit per program" point 7);
    `same_account_as` names an earlier entry that is a login of the same account: the same address in the same account of the provider, so both share one quota (ADR-1882, amendments of 2026-12-25 and, for both providers, of 2026-12-28);
    `subscriptions add --for-org <org_id>` (its admins) adds a subscription the organization owns, of the first program or with `--program` of the second (`--name` and `--note` optional there; the login continues with `subscriptions login --request <id>`);
    `subscriptions login`, `rename`, `note`, `logout` and `remove` with the ID of an organization's second-program subscription do for it what they do for a first-program one, the primary one included, `mailbox` too;
    `use`, `rename`, `note`, `logout` and `remove` take the caller's own subscription of either program by its ID (ADR-1882 as amended on 2026-12-27), and `use --measure` seals the empty use, which serves nobody, also on an organization's subscription;
    a use that names the user itself, the one for the own sessions, is shown as `own` true beside `orgs`; `use --own` gives it to any number of the user's subscriptions, without `--own` and `--no-own` it stays as it is, also that of the primary record, and `--no-own` or `--measure` ends it (ADR-1882 as amended on 2026-12-28);
    the user's own ID is no organization of `use`, `add` and `add-many`: it is `invalid_argument` with the reason `use`, before anything is sent;
    a login that names its subscription needs a device that keeps the records by their ID, else it is `hub_refused` with `program_device_outdated`; a new one always names its ID, also the organization's first; the primary one without a name, a note or a mailbox is a plain login, without its ID;
    every login of a stored record goes only to a device that takes the options (`program_parallel`, `subscription_parallel`), because an older one stores it without a mailbox the record holds;
    a login whose account another subscription of the organization, written before it, already has is taken back by the command that follows it to its end (`subscriptions login`, `claude login` or `program login`, with `--request` or `--wait`), whatever the program;
    it is `invalid_argument` with `same_account_login`, the other subscription's ID and `revoke_at`: a subscription the login made is removed, an existing one is logged out;
    a login names in `not_compared` each of the organization's subscriptions of its provider whose account was not compared (`id`, `provider` and why in `unverifiable`): its record does not open here (the code), or one of the two logins names no address (`no_address`), which is no match and takes no login back;
    every `transfer` to the organization does so for the subscriptions of the moved one's provider, the dry run in its entry, and `no_address` stops no move;
    a subscription that holds no login, the moved one or one of the organization, is compared with none and not named there;
    `remove` answers `revoke_at` of the removed subscription's program, by the kind the hub names, and none when no kind is known;
    a full program is `first_program_full` or `second_program_full`, a further subscription where the switch `org_program_subscriptions` is off `program_further_off` for a login and `program_exists` for a move, each with its next step;
    `org` names the organization's KAS login apart while the organization holds one (`kas`: ID and version, never a subscription; ADR-418 as amended on 2026-12-23; without one no `kas` field, as before);
    `addresses` stores the addresses that are due for the members or no longer match the record (ADR-1892 §6c): of the caller's own records (`own_addresses` of `GET /v1/me/subscriptions`), or with `--org` of the organization's records for an admin (`addresses` and `records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`);
    an own record the list leaves out is opened by the ID its entry names, and one that is gone by then has no entry;
    each record is opened, sealed with the member key of the organization's current epoch and written with `PUT /v1/subscriptions/{id}/addresses`; `written` names the records and organizations;
    every entry of `written` and `skipped` names the `provider` of its record by the `kind` the hub names, `null` for a kind the tool does not know;
    the stored address of an own record that names none is read after the record was opened, so an address of a former record of the same ID is never taken for it;
    each write names the version in the signed header of the record it opened and that record's signature (`sig`), never the entry's `version`; a record a login replaced since, or one deleted and created again, is `skipped` as `stale` (`409 version_conflict`), and the others are written;
    a verified record that names no address is written with the stored one that opens here, else it is `skipped` as `needs_login`, and its stored addresses stay; a record that does not verify, open or pass its contract is never written;
    a record due in more than 50 organizations is written in requests of at most 50 addresses (`MAX_WRITE`), and a refused record never stops the others;
    when a later request of a record is refused, `written` names the organizations the earlier ones stored and `skipped` the refusal with the organizations not stored (`orgs`);
    `skipped` names each record it could not store with `reason` and `next`.
    The `reason` is `unreadable` (its record does not verify, open or pass its contract), `needs_login` (neither the record nor a stored address names its account), `no_key` (no current member key), `stale` (`409 version_conflict`) or `failed` with its `code`.
    That `code` is the hub's code, else the reason of an answer without one such as `response_invalid`, else the tool's own code such as `hub_unreachable`;
    `no_log` names an organization whose log cannot be read or verified here, one entry per organization with `org` and `code`: its epoch is never guessed, and the other organizations and records go on;
    its `code` is the hub's code where the hub answered with one, else the reason of the failure (a crypto code, `log_genesis`, `log_chain`, `founder_untrusted` or `response_invalid` for a log or an answer that does not verify, `platform_root_key_missing`),
    else the tool's own code such as `hub_unreachable`; a crypto code of a log that does not verify here; `log_missing` for a log the account does not hold; `epoch_unknown` for a log that names no epoch of at least 1;
    `unsealed` names a record whose address cannot be sealed here, with the crypto `code`, and the other records go on;
    `transfer` moves the caller's own further subscriptions of an address domain to the organization item by item and back;
    before any job `transfer --domain` compares each match, for both providers, with the organization's subscriptions of its provider and with the matches before it: one of the same account stays (`same_account_as`), as does one that does not open (`unverifiable`) or whose access token is renewed within 45 minutes (`renewal_due` with `retry_after`), and the others move;
    the dry run names this in its entries, the answer or a failure of the job in `left_out` (the entry with its `reason`: `same_account`, `unverifiable` or `renewal_due`), and each of them names in `not_compared` the organization's subscriptions of these providers that were not compared;
    a job takes 200 subscriptions of both providers together, so more matches of `transfer --domain` move in several jobs one after another: the answer names every job in `transfers` (`transfer` is the first), `moved` and `items` hold those of all, and a failure names its job in `transfer_id` and the IDs of the ones before it in `transfers`; the same command moves the rest;
    `transfer --id` compares it in the same way for either program: one of an account the organization already holds is refused before any job (`same_account` with the other's `subscription_id`; the dry run names it in `same_account_as`);
    `transfer --id` moves exactly one own subscription, of either program, the one of the own sessions included, with its sealed use and its mirror, and `--back --id` one of the organization's that the caller moved there with any client; another one is `hub_refused` with `not_moved_by_you` (ADR-1882, amendment of 2026-12-25);
    a record with a name or a note that comes back holds the caller's permission for the own sessions in its sealed use, but not one that stays a further one beside the caller's primary record or because of an older device;
    an entry of a way back says `own_sessions` false when the caller's own sessions have no login of that program afterwards: the record serves others, or it is one of the first program with a name or a note and a device of the caller lacks `subscriptions.own_words` (ADR-1882 as amended on 2026-12-29);
    a hub that does not know `expected_sig` moves nothing (`hub_refused` with `signature_hub_outdated`): it could take the record of another account created again under the same ID;
    a record that is no later version of the one the move read is not moved: its item ends `failed` with `subscription_replaced`, so no later `--job` moves it, and the others go on;
    `transfer --program` moves the caller's own subscription login of the second program (its one primary `openai_subscription` record) to the organization by the same job, the same record sealed again, never two copies (ADR-1882 as amended on 2026-12-23);
    it becomes the organization's primary one, or a further one beside it, and `--back --job` brings exactly that one back; a login of an account the organization already holds is refused before any job (`same_account` with the other's `subscription_id`; the dry run names it);
    a login of either program that holds a refresh token and whose access token is renewed within 45 minutes is refused `invalid_argument` `renewal_due` with `retry_after` before any job, and a renewal stored meanwhile is sealed again after the hub's `version_conflict`;
    one that became due while the job ran stops with `invalid_argument` `renewal_due_job` with `retry_after` and the job's `transfer_id`, whose item stays pending: after `retry_after` `transfer --org --job <transfer_id>` goes on with exactly that job;
    every refusal after the job's start names its `transfer_id`, a start whose answer was lost or did not verify names the attempted one with the reason `transfer_unconfirmed` (look it up with `--job`; `not_found` when it was never recorded);
    a start while a pending item of an earlier job reserves the login is `invalid_argument` `transfer_pending` naming that job (the hub's `409 conflict` `duplicate`), which a new start releases once it is an hour old, its starter no admin of its organization or it moves the login to another organization;
    `org-rotate` draws the next epoch of the organization's credential key for every reader of the verified log and seals every record of the organization again under it - its subscriptions, its subscription of the second program, its KAS login and its company GitHub records -, all or nothing;
    `org-rotate` counts them by kind (`kinds`) only when the KAS login is among them; a record that does not open stops it with its reason before anything is sent;
    a record whose author left still opens (ADR-418 as amended), but a wrap of an epoch counts only while the admin who made the epoch is an admin (KM-35);
    when that admin is removed or demoted, every remaining admin gets `hub_refused` `org_key_missing` from `org-rotate`, `credentials show-kas`, `reveal-kas`, `set-kas`, `move-kas` and `subscriptions mailbox --from-kas`, and the rotation cannot start (ADR-1892, open questions);
    so also an admin that still holds an older epoch: the record's epoch, or the hub's current epoch of a refused write (`epoch_stale`) or rotation (`version_conflict`), lies above every held epoch after the wraps are read once more (`orgsubs`, module docstring); an epoch that arrives on that read is a concurrent rotation and keeps its refusal;
    `subscriptions org` lists such a subscription as `unverifiable` `org_key_missing`;
    so an admin who stays runs `org-rotate` before the admin who made the current epoch is removed or demoted (the error's `next` says so);
    in a session the hub sends no KAS login and refuses the rotation of an organization that holds one (`403` `human_only`), which the tool answers `not_in_session` (nothing changes; without a KAS login it runs there as before)
- Command: `browser open [--url U] [--session S | --wg W] [--idle N] [--wait N]`, `browser close --session S`
  - Effect: ADR-5285: a sandbox browser without a prompt and without a model, or the browser of a session; answers `session_id`, `task_id`, `browser_id`, `page_url`, the snapshot, `session_vm` and `closes_at`; waits up to 600 s (`--wait` 1 to 900) and takes a second sandbox when the first one is gone or its VM stands still.
    A page that did not load is `browser_failed` `action_failed` with the `session_id` and `task_id` of the browser, which stays open.
    `close` ends the browser, and the task when `browser open` made it for the caller and nobody prompted it (`task_closed`; 03-api.md §4.6, `unprompted`).
- Command: `browser navigate|snapshot|click|hover|type|select|press|scroll|wait|screenshot|tabs|upload|download|evaluate|dialog --session S …`
  - Effect: one action of 13-work-vm.md §13.4 through the tunnel of §13.4a; answers the page after it, `human_check` with `human_note`, and `closes_at`.
    `type` takes `--text` or `--item [--field]`, a vault value typed only on the `https` origin of the item's `url`.
    A failed action is `browser_failed` `action_failed` with `message` and the page (`failed`).
    A value the device would refuse is `invalid_argument` `step_value` before anything runs.
    `--output` is always a new file with mode 0600 in the place of a former one; a link is `output_unwritable`.
- Command: `browser run --session S [--file F]... [--output DIR] < steps.json`
  - Effect: 1 to 100 steps `{"do": <command>, …}` in one conversation; all are checked before the first one runs; stops at the first that fails and names `step` and `steps`; a step names its files by their plain names, which `--file` and `--output` place.
- Command: `browser handover --session S [--wait N]`
  - Effect: opens the same browser on the user's screen like `vnc --session` and returns when the user closed the viewer: `handed_over`, `screen` with the reason, and the page as it is then.
- Command: `vnc (--login R | --session S | --task T | --mac S) [--wait S] [--trace FILE]`
  - Effect: ADR-106 section 3b: the agent opens for its user the screen of a check for humans (a login's sandbox) of an open platform browser or of a dedicated Mac: `vnc.open {kind,id}` to the device, a listener on `127.0.0.1` only, the viewer started by the tool, connected (Screen Sharing on macOS, else `vncviewer`);
    the tool hands it the one-time password through a script on standard input or a pipe, never in another program's arguments or in the result (on stderr only where no viewer starts),
    only the local connection that answers the one-time password in the tool's own RFB handshake joined, the tunnel through `GET /v1/vnc/{request}` with the tool's own WebSocket client (`agent_platform.wsclient`), encrypted with the key of the device's answer; returns when the connection ends (`reason`).
    Every viewer of RFB 3.x is taken (ADR-106 section 4b).
    A viewer whose handshake fails is named on stderr at once; when none was joined, the result carries `handshake {step, reason, received?}` beside `local`: `handshake_failed` when the time for a viewer ran out, `unpaired` when the device did not join the tunnel, `refused` when its stream ended first; `local` `not_opened` means that nothing connected.
    With `--trace` it writes type, size and time of every message of the joined connection to the file (mode 0600), and behind a message it cannot read only size and time of each chunk (`unread`), never a content, and names the file under `trace` (ADR-106 section 4c); `invalid_argument` `output_unwritable` before the request when the file cannot be made.
    A device whose runner is older than ADR-106 section 3b answers `no_device` `device_outdated`; never in a session (`not_in_session`)
- Command: `settings set [--model-access] [--model] [--subagent-model <model-id|default>] [--locale] [--fallback on|off] [--fallback-platform on|off] [--theme system|light|dark]`
  - Effect: `PUT /v1/me/settings`; the two fallback settings of ADR-081 §1 (sent only when asked for or when the hub's settings carry them); `--model` is the default model of every task that has none of its own (ADR-641, `task model`), the model of the main agent;
    `--subagent-model` is the model of the person's subagents (ADR-1032, `settings.subagent_model_id`): a child session a main agent starts without naming a model runs it, before the task's model - `default` clears it (like the main agent), without the option the body names no such field and the hub keeps the stored one,
    only the form of the model ID is checked by the tool (`invalid_argument`, reason `model_invalid`), and a model the hub does not offer for the access preference is `invalid_argument`, reason `model_unknown`, whose next step names `agent-platform models`; `status` shows it in `settings` next to `model_id` while one is set;
    `--theme` is the theme of the web client (WM-04, ADR-906 §10: `system` follows the device) – the hub takes it whether its feature `work_management` is on or off (owner decision of 2026-12-18), so the tool asks for no switch (a hub from before that decision refuses it while the feature is off with its `400 request_invalid` at `/theme`);
    without the option the body names no theme and the hub keeps the stored one
- Command: `telegram status|connect --confirm-notice [--username]|link [--request <id> [--wait N]]|unlink <telegram user id>|disconnect`
  - Effect: ADR-706: the user's own Telegram bot of the hosted orchestrator, the settings section "Telegram" of 06-web.md §8.4 (a new `link` answers the code at once, `--wait` only with `--request`, else `invalid_argument` `wait_needs_request`;
    `telegram_bot` record, token from stdin only, never as an argument, never printed or logged - the user's agent runs all five, `connect` too, on a command line or through the connector's `run` with the token as its `stdin`, however the user gave it (owner rule of 2026-12-10), and passes `--confirm-notice` only after the user agreed -, `GET /v1/me/telegram`,
    the device request `telegram.link` - `hub_error` `peer_outdated` with the `devices` whose runner has no Telegram bridge yet; another user's bot `bot_in_use`) – commands of the user's agent, which the hosted orchestrator runs for its user as well (ADR-1528)
- Command: `api <METHOD> <path> [--body …]`
  - Effect: the generic signed call
- Command: `org list|create|show|leave|rotate|catch-up`, `org rename --org --name`, `org invite --org [--role admin|member] [--wg …] [--expires-hours] [--message <text>|-] [--name]`, `org invite-revoke --org --invite`, `org join`, `org admit --org --user <id|account code> --name [--role admin|member] [--wg …]`, `org member-name --org --user <id|account code|invite id> --name`,
  `org invitees [--org]`
  - Effect: organizations and invitations of every role (`show` gives an admin the state of each user invitation: open, opened, registered, accepted, KOR-36), joining with an invitation (the result carries the inviter's request message as `message` when the package has one; a log with an `admit` is verified with the platform log;
    an `accept` the hub stored although its answer got lost counts as joined once the membership and the verified log show it), admitting an existing account directly and the accounts of the user's own platform invitations (ADR-060; every identity verified against the platform log like in the web client), leaving, owed key rotations and catch-up wraps;
    names of people (ADR-073: `org show` lists `name_source` per member and writes the user's own name into an org opened without one).
    Names of the organization (`agent_platform/orgname.py`, twin of `web/src/core/org/orgname.ts`): `create` names the default workgroup like the organization, the private organization of `register` and its default workgroup are "Privat <display name>";
    `rename` (admins) writes a new `org.profile` and, in the same request, a `wg.profile` naming the default workgroup alike while its name still follows the organization's (the old org name, "Default" or "Standard"; a name chosen on purpose stays);
    `org show` by an admin writes the names of the default workgroup and the private organization once (a default workgroup still called "Default"/"Standard" is named like the organization;
    for the founder only – its signing key is the log's `founder` – a private organization still called "Private"/"Privat" or "Privat <an earlier own name>" is named "Privat <own name>", with its default workgroup while that still follows) and returns `org_names` (`renamed`, `kept`, `not_admin`, `no_key`, `failed`;
    the view is answered whole all the same, and a write that failed stands in `refused` with the step `org_names`)
- Command: `org unique-name --org [--set NAME | --clear]` (ADR-2813)
  - Effect: the organization's unique name in its links (`agent_platform.orguniquename`): without an option its entry of `GET /v1/me` as `unique_name`, `former_names` and `address`; `--set` and `--clear` (admins) send `PUT /v1/orgs/{org}/unique-name` and answer the state after it.
    The hub decides the form and who may hold a name: `params_invalid` at `/unique_name` is `invalid_argument` `unique_name_invalid`, `409 conflict` is `hub_refused` with `reason` `name_taken` or `names_limit`, `403` is `not_admin`; a hub from before the names is `hub_outdated` with nothing sent.
    The help says that the unique name is part of addresses and readable by the platform, unlike the encrypted display name; `org list`, `org show` and `status` show `unique_name` and `former_names` too.
    `--org` takes the ID alone, in this command as in every other.
- Command: `member list|role|remove --org`
  - Effect: the members with their role and access (explicit, or `inherited` as an admin, ADR-058); role changes and removal with the key rotation that follows
- Command: `wg list|create|rename|grant|ungrant|archive|settings`, `wg placement [--auto] [--vm-per-task on|off]`, `task create [--device <id> [--vm <id>]|--auto]`, `wg logs --wg <id> [--on|--off|--before <next_before>] [--limit <n>]`, `repos list|allow|disallow --wg`
  - Effect: workgroups (`my_access`, `my_access_inherited`) and their placement (ADR-075 section 6 as rule E-78 changes it: a workgroup has no default device, `wg placement --auto` clears one stored before; only a platform operator's `task create --device` names a device for one task, as a preference;
    `--auto` names `placement: "automatic"`, KONZEPT E-58), grants (`ungrant` acts on the explicit access only), the workgroup settings, the release of production logs and the record of the workgroup's log queries (`GET`/`PUT /v1/workgroups/{wg}/logs`, ADR-775; switching needs an admin of the organization) and allowed repositories
- Command: `repo merge-owner list --org <id>`, `repo merge-owner set --org <id> --person <person_id> --merges on|off`
  - Effect: the persons whose finished pull requests the hub merges at once (`GET`/`PUT /v1/orgs/{org}/merge-owners`, ADR-695 addendum of 2026-12-28) with `counts`; `set` only by an admin, never from a session (`mode_needs_instruction`); a `--person` that is no UUIDv7 is `invalid_argument` before anything is sent
- Command: `pr merge-after --pr <pull> [review1|inherit] [--org <id>]`, `task merge-after --task <id> [review1|inherit]`
  - Effect: whether an admin released one pull request, or one task with every pull request it created or adopted, to merge after Review 1 (`GET`/`PUT …/merge-release`, ADR-1153 amendment of 2026-12-30): shown without a value, set with one;
    only an admin sets it, never a session (`mode_needs_instruction`), and a pull request that takes no release is `hub_refused` with `merge_release_not_core`, `merge_release_release_pull` or `merge_release_release_base`,
    and one whose ID the hub has not read yet with `merge_release_pull_unread`;
    `pr show` carries the answer as `merge_release` with one line `merge_release_line`; a failed read is `merge_release_error` with its code, stands in `not_read` and never fails the command
- Command: `task create --id <task_id>`, `task capture --id <task_id>`
  - Effect: the task ID the creation uses (a UUIDv7, checked before anything is written; without it a new one): a failed `task create` names the `task_id` it sent, a failed `task capture` when the task may exist all the same (`hub.may_have_taken_effect`) or was captured before a later step failed,
    and the same command again with `--id` never creates a second task (a failed `task capture --new-topic` also names the `topic_id` it wrote or may have, and its repetition takes `--topic <topic_id>` instead of `--new-topic`, after `topic create --topic <topic_id>` with its name, so no second topic arises) - the hub refuses a new sealing under a known ID (`409 id_conflict`),
    and the tool answers the task that exists in that workgroup (`GET /v1/tasks/{task}`) with `existing: true`; in another workgroup the refusal stands (§8.3)
- Command: `device list|assign|unassign|rename|invite`, `device assign --wg <id>|--org <id>`, `device unassign --org <id> --device <id>`
  - Effect: execution devices: the platform device from the verified platform log, an own computer through a device invitation; with their VMs and load, assigned to a workgroup or to the whole organization (ADR-075); a device of the log whose hub row carries `retired` is in no list, count or choice of the tool (`device list`, `org show`, the device rule of a new task;
    an admin sees a retired org device under `retired` with the `member remove` that takes it out, ADR-1006)
- Command: `device retire --device <id> --reason <text>` (ADR-1006, feature `device_retirement`)
  - Effect: a platform operator retires a device that will not return (`POST /v1/platform/devices/{device}/retire` with `confirm` = the device):
    the tool checks the UUIDv7 and the reason rule of the pause first (`invalid_argument`, reasons `device`, `reason`), reads `features` of `GET /v1/config` and ends with `hub_refused`, reason `device_retirement_off`, before it sends anything while the feature is off; an online device is `hub_refused` `device_online`.
    The result is the hub's answer with `next`: the root's `agent-hub platform decertify` for `owed.platform_decertify`, `agent-platform member remove --org <org> --user <device>` for an admin of each org of `owed.org_removal`.
    `device list` leaves a retired device out of `devices` and names it for an admin under `retired` with that `next`
- Command: `device add|remove --this-computer`
  - Effect: the computer the agent runs on as an own execution device (ADR-074): checks of the Mac (fixable ones opened, E-05), the release of the hub's download area verified with the release keys of this installation (`latest.json` signature and expiry, package digest), a device invitation (`--wg`, else the default workgroup), the code in a 0600 request file,
    **one** administrator dialog (`osascript`, the root script of `agent_runner.install.admin`; none when the caller already has the rights, E-27: as root the same script runs directly, after a successful `sudo -n true` under `sudo -n`; `admin` in the result names the way: `dialog`, `sudo`, `root`), then the public state `state.json` until the enrollment;
    `remove` unpairs (`remove` with rotations) and runs the helper's removal the same way (one dialog or none), printing `removed` and `leftovers`.
    `add` is run as the account that is to own the device (`invalid_argument` `owner_root`, `owner_not_regular` below user ID 501).
    Errors `mac_unsupported`, `release_unavailable`, `admin_cancelled`, `install_failed`, `device_installed`, `not_installed`
- Command: `window install|new|open|url|log` (CLD-01, ADR-484, E-51; ADR-544, E-56)
  - Effect: a normal platform task whose agent - of the first or the second agent program - runs in this terminal as a real `tmux attach` over OpenSSH to a session's pane in its VM (the main session's, or with `--session` any session of the task, a subagent's too: E-56, change of 2026-12-04), on the platform's subscriptions;
    on this computer only the person's own `ssh` runs (and the window, which passes its bytes on), while the window is open: `install [--org <id>] [--wg <id>]` chooses the workgroup (the only fitting organization's default one, else a numbered list in a terminal,
    else `org_ambiguous` with `orgs`) and puts `DFX Cloud Task.command` on the desktop (a double click opens Terminal with `window new --wg <wg>`), registers the handler of the web's button "tmux starten" - the AppleScript applet `~/Applications/DFX Agent Link.app` (`osacompile`, identifier `swiss.dfx.agent.link`, URL scheme `dfx-agent`, signed again ad hoc, registered with `lsregister -f`;
    built only when missing or not current, so a repeated install changes nothing; a foreign app at that place is left alone, `install_failed` `handler_foreign_app`; a failed `osacompile` or `codesign` is `install_failed` `handler_osacompile` or `handler_codesign`;
    without `osacompile` nothing and a sentence) - nothing else is installed - and ends what the removed local session of E-47 (ADR-308) left on this computer, saying each in words (`ended`):
    the icon `~/Desktop/DFX Agent.command` (that file only), the old tmux server of local sessions `/tmp/dfx-agent-<uid>/tmux` (`kill-server`, with the Claude Code in it) and the process holding the old bridge's lock `bridge.lock` (SIGTERM, found with `lsof`);
    `new [--wg <id>] [--model <model_id>]` asks nothing, creates the task with `task.meta` only and `start` (`POST /v1/tasks`: the main session starts without a first prompt; `--model` its `model_id`, ADR-641 - the desktop program passes none) and opens its window; `open <task> [--session <session>]` (any task the person may read, also from another computer, several side by side;
    `--session` names one of the task's sessions, else `invalid_argument` `session_not_in_task`, and its window closes once that session ended instead of waiting for the next main session) says in one line that the agent starts while the session has no pane, then sends `terminal.attach` to the session's device (a device that announced `terminal`;
    slot = the window), starts the person's `ssh` against a loopback port joined with the hub's tunnel and gives this terminal to it - for a device that announced `terminal.files` through a pseudo terminal of the window that passes the keys on and looks at them only for a file dragged in or an image pasted with Ctrl+V (`windowfiles`, `ptyrelay`;
    ADR-544 section "Files into the window"): such a file is uploaded as a prompt attachment of the task's workgroup (`task:write`, the limits of `task prompt --file`), named in a follow-up `{session, files}` of the window's `terminal.attach` request, and the pane gets its path in the VM;
    a refusal is one line on the terminal's last row: `Ctrl-b d` ends the window, a broken connection is made again by itself, an ended pane waits for the task's next session; a reader watches (`tmux attach -r`); without a terminal a Terminal window runs `open`, and without Terminal the command is named (`opened: none`);
    `url <link>` is what the handler runs for a link of the button: it takes only `dfx-agent://open?task=<task>&session=<session>` with two UUIDv7, or the screen link below (anything else `invalid_argument` `link_invalid`, nothing run), asks the hub nothing and opens a Terminal window with `window open <task> --session <session>`;
    for the link of the button "Bildschirm übernehmen", `dfx-agent://screen?request=<request>&pass=<pass>&key=<key>` (ADR-106 section 3a), it opens the client end `GET /v1/vnc/{request}`, signed with its own key and with the person's one-time pass, and Screen Sharing on a loopback port, and the person types the one-time password of the page there;
    `log <task>` prints the task's text log from its beginning and live (`task follow`, control characters removed, times in the computer's local time) and its situation in words.
    Errors `ssh_missing`, `install_failed` (the handler, see above), `terminal_refused` (`osascript` failed, mostly a refused macOS question whether the program may control Terminal; the handler's applet then shows an alert)
- Command: `credentials list|set-api-key|set-mailbox|set-kas|show-kas|reveal-kas|move-kas|delete-kas|check|delete|rotate`, `credentials provider list|set|remove|check`, `claude login`, `program login`, `github status|connect|disconnect|accounts|primary|remove|rewrap`, `github default set`
  - Effect: credentials sealed under `CK` on this computer (`set-kas --login` stores the login of the KAS account at the mail provider with its password from stdin; `list` shows the login only), checks and logins through a device request, the `CK` rotation the web client's job runs;
    the organization's KAS login (ADR-418 as amended on 2026-12-23, `agent_platform.orgkas`), only on a hub with both `org_kas` and `org_subscriptions` on (`features.org_kas` and `features.org_subscriptions` of one `GET /v1/config`; with either off everything is as with `org_kas` off, also at the hub and in the web);
    else `set-kas` stores the user's own record as before and the other commands are `hub_refused` `org_kas_off`; with the switch on the hub refuses a user's own `kas` record (`hub_refused` `org_owned`, a tool from before);
    `set-kas [--org]` seals it under the organization's key;
    the organization is `--org`, else, of the team organizations the caller joined by its own act, the only one whatever the role there, among several the only one the caller is an admin of (no team organization `kas_org_missing`, none the caller joined itself `kas_org_unconfirmed`, several and an admin of several or of none `kas_org_ambiguous`; a private organization only by `--org`);
    a store keeps a running takeover's reservation (`takeover`), and `show-kas` shows login, version, author and last change and a running takeover of `--from-kas` (`takeover {by, until}`);
    `reveal-kas` prints the password only for the user's own identity (`owner_only` for an agent, refused in a session) after `POST /v1/orgs/{org}/kas/reveal` recorded it, exactly as stored (the JSON string of `password` keeps every space, tab and line break);
    every refusal of a command of one organization names it (`org_id`), and its `next` names `--org <org_id>` in every command of that organization;
    `move-kas` moves the user's own record from before without the password (`org_kas_exists` while the organization holds one; `kas_unverifiable` when the own record does not open, `kas_resign_first` when a replaced agent of the user wrote it: `credentials rotate --force` first; `kas_not_admin` for a caller who is no admin of the organization, before the own record is read);
    `delete-kas` removes the record it read, named by its ID and version (`version_conflict` when another admin stored one meanwhile, `kas_takeover_running` with `until` while a `--from-kas` run holds a record that opens on the caller; one that does not open is deleted by its header, and the run stops with `takeover_lost`; `org_kas_missing` without one or for a caller who is no admin);
    never in a session (the owner's order of 2026-12-23): `show-kas`, `reveal-kas`, `move-kas` and `delete-kas` are refused there (`not_in_session`), `set-kas` while both `org_kas` and `org_subscriptions` are on, and the hub answers an agent paired to a session `403 forbidden` `human_only` on every route of the organization's KAS login and never sends it the record;
    with the switch on `list` marks a user's own `kas` record `must_move: true` with a `next`, and the answers of `set-kas`, `show-kas` and `subscriptions mailbox --from-kas` carry `own_kas {version, next}` naming their organization;
    every such `next` follows one rule: for an admin of the organization `move-kas --org <org>` (of the organization the tool takes without `--org`, else with `--org <org_id>` to fill in),
    for a caller who is no admin there an admin's `set-kas` and then `credentials delete --kind kas`, and for a record a replaced agent wrote `credentials rotate --force` first;
    the admin role comes from the `GET /v1/me` the command read to resolve the organization;
    `credentials provider list|set|remove|check` (ADR-1027) the model access of the family `google`, never under `CK`: `set --kind google_api_key` seals the API key from stdin to every central executor the hub lists, each verified first against the platform log and its central certificate (`no_device` `central_unavailable` without one,
    `hub_refused` `device_not_assigned` for one that does not verify),
    `list` shows kind, version and whether a central executor can use it now (never a key), `check --kind google_api_key|google_subscription` is the device request `model.check` to the central executor the hub prefers for `model_access`;
    the second program's family `openai` is no part of it since the owner decision of 2026-12-14 (its key and subscription login are records under `CK`: `credentials set-api-key --family openai`, `credentials set-subscription --family openai`), only a row of it stored before is listed and removable (`remove` takes every kind);
    `program login [--mode manual|automatic] [--email] [--device] [--request] [--wait]` is that subscription's login on a device that runs it (purpose `program_parallel`: it announced `login.program` and `login.program_options`): the device request `program.login {kind: "openai_subscription"}`,
    whose `authorize` address is opened in the browser with the code to confirm there, and the device stores the record under `CK` itself;
    it is the login of the person's own primary record, and `--request` an alias of `subscriptions login --request`;
    `--email` is the address of the automatic login (`invalid_argument` `email` for the manual one), and the login goes only to a device of the purpose `program_parallel`, because an older runner stores it without a mailbox the record holds;
    `claude login` goes the same way to a device of `subscription_parallel` whose runner keeps the stored name, note, use and mailbox (`subscriptions.own_words`), and either one's automatic login waits for the person at a check for humans (ADR-1882 as amended on 2026-12-29);
    either one's `done` says `own_sessions` false, with `next`, when the record's stored use does not name the user, or when the first program's has a name or a note and no use: the login keeps the use, so the user's own sessions do not run on it until the user chooses the use again (ADR-1882 as amended on 2026-12-29);
    `program login --org <org_id>` (admins of the organization, ADR-1882 as amended on 2026-12-21 and 2026-12-23) is the organization's subscription of the program: the request names the organization and goes to a device that holds the organization's credential key, as `claude login` of the organization, which stores the record under that key for every session of the organization;
    its renewal and the reading of its quota are the elected key holder's, as for the organization's first-program subscriptions;
    only on a hub with `multi_agent` on (`features.multi_agent` of `GET /v1/config`), else `hub_refused` `multi_agent_off` before anything is sent;
    `github connect --token -` (ADR-065) reads an existing GitHub token from stdin only and sends it only inside the `github.connect` request sealed to the device, which checks and stores it; `github connect --from-gh` (KOR-65) does the same with the token of this computer's GitHub CLI login (`gh auth token --hostname github.com`;
    none: `github_login_missing`), so an agent connects GitHub without a browser in one command; `github connect --app oauth_app|github_app` names the device flow (default: the device's preferred one, the OAuth App when set up); `github status` names login, scopes, source and whether the platform minted the token, `disconnect` whether the devices revoke it at GitHub
- Command: `org skills show|set|clear --org [--wg]`
  - Effect: the organization's skill source (ADR-433): `show` the organization's source, the workgroup's override, the source a session of the workgroup uses and the newest starts of the org audit (`session.skills`: commit, number of skills or error);
    `set --repo owner/name --ref <branch or SHA> --manifest <path>` and `clear` write a sealed `settings.skills` event of the org scope (admins, `not_admin` otherwise; `invalid_argument` with `repo_invalid`, `ref_invalid`, `manifest_invalid` or `wg_not_in_org`)
- Command: `rules show|set|clear|sync`
  - Effect: the personal rules (ADR-344): `show` the stored text and version (`unverifiable` with a code when the record does not open), `set` stores Markdown from stdin (`invalid_argument`, reason `rules_invalid`, outside the contract), `clear` deletes them;
    `set`, `clear` and `sync` keep `~/.claude/rules/agent-dfx-swiss.md` (or `$CLAUDE_CONFIG_DIR/rules/`) in line for the Claude Code sessions of this computer, `claude watch` runs `sync` every round
- Command: `github accounts`, `github connect --org|--identity|--signing-key`, `github connect --org --app-id --private-key [--client-id] [--installation] [--identity]`, `github primary|remove --identity`, `github default set --org|--wg`, `task create --github-identity`, `task github-identity` (KOR-47, ADR-078)
  - Effect: the GitHub identities like the web client: own accounts opened and checked on this computer, company accounts by metadata only (no client opens them, KM-35);
    a company connection's answered body (`github connect --org` without `--app-id`) is stored only when it is the operator's account (`source` `operator`, ADR-078 §7), sealed under a fresh epoch of the organization's credential key for its devices - a person's token is no company account (ADR-681): any other body is `github_app_refused` with reason `token_company` and nothing is stored;
    that fresh epoch seals no other record again, so while the organization holds its KAS login whose author left (no reader of the key any more), the hub refuses the write and the tool answers `hub_refused` `org_rotate_first` with `org_id`, nothing stored, its `next` the rotation `subscriptions org-rotate --org <org_id>` by an admin who stays (ADR-418 as amended on 2026-12-23);
    defaults and the task's account; `github accounts` prints per workgroup the accounts a task may choose and the one "Automatic" names as the hub computes them (`choices`, E-58); without `--device` every device request goes to the device the hub prefers for its purpose (`GET /v1/me/devices?purpose=…`, the web client's choice; the tool only checks its keys against the verified logs);
    `task operations` names the account and the triggering human (an App by its bot login `<slug>[bot]`); a GitHub App as company account (ADR-681, `agent_platform.githubapp`):
    the tool reads the App's private key file (never printed), signs the App JWT (`agent_runner.github.app.app_jwt`), reads `GET /app` (an App whose owner is no GitHub organization is `github_app_refused` `owner_not_organization`), `GET /users/<slug>[bot]` and the installations (`GET /app/installations`,
    or `GET /app/installations/{id}` per `--installation`) from GitHub (`AGENT_PLATFORM_GITHUB_API_URL`), builds the App form of `contracts/credentials/github.json`, and stores it like a company connection with `app {app_id,slug}` for the hub, without a device; it prints record ID, slug, App ID and installations;
    `github accounts` names such a record `kind` `github_app` with `slug`, `app_id` and its enabled workgroups (`wg_ids`)
- Command: `credentials list|set-api-key|set-mailbox|set-kas|show-kas|reveal-kas|move-kas|delete-kas|check|delete|rotate`, `credentials provider list|set|remove|check`, `claude login`, `program login`, `github status|connect|disconnect|accounts|primary|remove|rewrap`, `github default set`
  - Effect: credentials sealed under `CK` on this computer (`set-kas --login` stores the login of the KAS account at the mail provider with its password from stdin; `list` shows the login only), checks and logins through a device request, the `CK` rotation the web client's job runs;
    the organization's KAS login (ADR-418 as amended on 2026-12-23, `agent_platform.orgkas`), only on a hub with both `org_kas` and `org_subscriptions` on (`features.org_kas` and `features.org_subscriptions` of one `GET /v1/config`; with either off everything is as with `org_kas` off, also at the hub and in the web);
    else `set-kas` stores the user's own record as before and the other commands are `hub_refused` `org_kas_off`; with the switch on the hub refuses a user's own `kas` record (`hub_refused` `org_owned`, a tool from before);
    `set-kas [--org]` seals it under the organization's key;
    the organization is `--org`, else, of the team organizations the caller joined by its own act, the only one whatever the role there, among several the only one the caller is an admin of (no team organization `kas_org_missing`, none the caller joined itself `kas_org_unconfirmed`, several and an admin of several or of none `kas_org_ambiguous`; a private organization only by `--org`);
    a store keeps a running takeover's reservation (`takeover`), and `show-kas` shows login, version, author and last change and a running takeover of `--from-kas` (`takeover {by, until}`);
    `reveal-kas` prints the password only for the user's own identity (`owner_only` for an agent, refused in a session) after `POST /v1/orgs/{org}/kas/reveal` recorded it, exactly as stored (the JSON string of `password` keeps every space, tab and line break);
    every refusal of a command of one organization names it (`org_id`), and its `next` names `--org <org_id>` in every command of that organization;
    `move-kas` moves the user's own record from before without the password (`org_kas_exists` while the organization holds one; `kas_unverifiable` when the own record does not open, `kas_resign_first` when a replaced agent of the user wrote it: `credentials rotate --force` first; `kas_not_admin` for a caller who is no admin of the organization, before the own record is read);
    `delete-kas` removes the record it read, named by its ID and version (`version_conflict` when another admin stored one meanwhile, `kas_takeover_running` with `until` while a `--from-kas` run holds a record that opens on the caller; one that does not open is deleted by its header, and the run stops with `takeover_lost`; `org_kas_missing` without one or for a caller who is no admin);
    never in a session (the owner's order of 2026-12-23): `show-kas`, `reveal-kas`, `move-kas` and `delete-kas` are refused there (`not_in_session`), `set-kas` while both `org_kas` and `org_subscriptions` are on, and the hub answers an agent paired to a session `403 forbidden` `human_only` on every route of the organization's KAS login and never sends it the record;
    with the switch on `list` marks a user's own `kas` record `must_move: true` with a `next`, and the answers of `set-kas`, `show-kas` and `subscriptions mailbox --from-kas` carry `own_kas {version, next}` naming their organization;
    every such `next` follows one rule: for an admin of the organization `move-kas --org <org>` (of the organization the tool takes without `--org`, else with `--org <org_id>` to fill in),
    for a caller who is no admin there an admin's `set-kas` and then `credentials delete --kind kas`, and for a record a replaced agent wrote `credentials rotate --force` first;
    the admin role comes from the `GET /v1/me` the command read to resolve the organization;
    `credentials provider list|set|remove|check` (ADR-1027) the model access of the family `google`, never under `CK`: `set --kind google_api_key` seals the API key from stdin to every central executor the hub lists, each verified first against the platform log and its central certificate (`no_device` `central_unavailable` without one,
    `hub_refused` `device_not_assigned` for one that does not verify),
    `list` shows kind, version and whether a central executor can use it now (never a key), `check --kind google_api_key|google_subscription` is the device request `model.check` to the central executor the hub prefers for `model_access`;
    the second program's family `openai` is no part of it since the owner decision of 2026-12-14 (its key and subscription login are records under `CK`: `credentials set-api-key --family openai`, `credentials set-subscription --family openai`), only a row of it stored before is listed and removable (`remove` takes every kind);
    `program login [--mode manual|automatic] [--email] [--device] [--request] [--wait]` is that subscription's login on a device that runs it (purpose `program_parallel`: it announced `login.program` and `login.program_options`): the device request `program.login {kind: "openai_subscription"}`,
    whose `authorize` address is opened in the browser with the code to confirm there, and the device stores the record under `CK` itself;
    it is the login of the person's own primary record, and `--request` an alias of `subscriptions login --request`;
    `--email` is the address of the automatic login (`invalid_argument` `email` for the manual one), and the login goes only to a device of the purpose `program_parallel`, because an older runner stores it without a mailbox the record holds;
    `claude login` goes the same way to a device of `subscription_parallel` whose runner keeps the stored name, note, use and mailbox (`subscriptions.own_words`), and either one's automatic login waits for the person at a check for humans (ADR-1882 as amended on 2026-12-29);
    either one's `done` says `own_sessions` false, with `next`, when the record's stored use does not name the user, or when the first program's has a name or a note and no use: the login keeps the use, so the user's own sessions do not run on it until the user chooses the use again (ADR-1882 as amended on 2026-12-29);
    `program login --org <org_id>` (admins of the organization, ADR-1882 as amended on 2026-12-21 and 2026-12-23) is the organization's subscription of the program: the request names the organization and goes to a device that holds the organization's credential key, as `claude login` of the organization, which stores the record under that key for every session of the organization;
    its renewal and the reading of its quota are the elected key holder's, as for the organization's first-program subscriptions;
    only on a hub with `multi_agent` on (`features.multi_agent` of `GET /v1/config`), else `hub_refused` `multi_agent_off` before anything is sent;
    every reader (`credentials list`, `github status`/`accounts`, `subscriptions list`, `mailbox list`) accepts as author only the user, the active agent, another active agent of the user that no verified log revokes (ADR-432) or a device the verified logs entitle to the user's `CK` (`author_key`);
    the other reads of a primary record (`read_record`) accept the user, the active agent and another active agent of the user (ADR-432), and for the kind `telegram_bot` only also a device entitled to the user's `CK`, which writes its next version when it links a Telegram account (ADR-706 §3, the addendum of ADR-082 §9.14) (ADR-082 §9.5);
    a record a replaced agent of the user wrote last is `unverifiable` `author_not_writer` with `next` `credentials rotate --force` (only such a record: a foreign or revoked author gets no `next`), whose rotation re-signs it: the primary records in the rotation (§9.5's rule;
    a record under an epoch only a former agent wrapped above the newest epoch of the user, the actor or an active agent is deleted instead, ADR-082 §9.15), the further GitHub identities, subscriptions and mailboxes right after it (`github_resealed`, `subscriptions_resealed`, `mailboxes_resealed`, or `*_rewrap_error`;
    then the personal vault items, `vault_resealed`), opened with the re-signer's rule of ADR-082 §9.14 (an agent replaced by a higher generation of the user at the same `seq` and not revoked by its owner before, chain ending at an agent that is not revoked or that the hub revoked only because its session ended, listed by the hub as revoked for `replaced` or, ended with its orchestrator session,
    `session_ended`, for what it signed before it was replaced, 300 s clock margin, a subscription whatever its `ts`, which may be the one of the version it replaced);
    the checks around every writing command run the same further steps once per replaced agent not yet handled (`upkeep.resigned`), also after another client rotated - for every replaced agent, also one a pairing on another computer replaced (ADR-082 §9.14 names the accepted residual risk);
    `credentials rotate` re-signs also for one handled before and runs the further steps also when no rotation is owed or one is blocked (`credentials_blocked` then carries their results); a write over a primary record a former agent wrote (replaced or disconnected) is refused (`author_not_writer`);
    `github connect --token -` (ADR-065) reads an existing GitHub token from stdin only and sends it only inside the `github.connect` request sealed to the device, which checks and stores it; `github connect --from-gh` (KOR-65) does the same with the token of this computer's GitHub CLI login (`gh auth token --hostname github.com`;
    none: `github_login_missing`), so an agent connects GitHub without a browser in one command; `github connect --app oauth_app|github_app` names the device flow (default: the device's preferred one, the OAuth App when set up); `github status` names login, scopes, source and whether the platform minted the token, `disconnect` whether the devices revoke it at GitHub
- Command: `rules show|set|clear|sync`
  - Effect: the personal rules (ADR-344): `show` the stored text and version (`unverifiable` with a code when the record does not open; `author_not_writer` with the `next` of `credentials list` when another author wrote it, ADR-082 §9.14), `set` stores Markdown from stdin (`invalid_argument`, reason `rules_invalid`, outside the contract), `clear` deletes them;
    `set`, `clear` and `sync` keep `~/.claude/rules/agent-dfx-swiss.md` (or `$CLAUDE_CONFIG_DIR/rules/`) in line for the Claude Code sessions of this computer, `claude watch` runs `sync` every round
- Command: `mission show [--doc] [--json]`, `mission set --doc (--text|--file) [--base-version --base-record]`, `mission repositories add|remove --repo`, `mission instructions add --text [--date]`, `mission history [--doc] [--before]`
  - Effect: the mission every orchestrator of the user shares, local and hosted: four documents, `mission` (text), `repositories` (`owner/name`), `instructions` (the user's standing instructions in the user's own words, each with its date) and `state` (what the next pass needs), each one credential record `orchestrator_<doc>` sealed under the user's `CK` (04-crypto.md §4.4);
    `show` answers `documents`, each with `status`, `version`, `record` (the ID of its credential record), `written_at`, `author` and its content: `default` (nothing stored: version 0 and, for `mission`, the general text the repository ships), `stored`, or `unverifiable` with the `code` of `rules show`, which hides no other document
    (`header_invalid`: the signed header names another kind than the one asked for; `read_record` opens no such record of any kind, and nothing is written on it);
    `set` replaces a document and names the version and the record it is based on: without `--base-version` and `--base-record` only a document nobody stored (`invalid_argument`, reason `mission_base_missing`), with another version or record than the present one it changes nothing (`mission_base_stale`),
    both with the present `version` and `record`, also when another orchestrator writes at the same moment or the document was deleted and created again;
    a content outside the contract is `mission_invalid`, one above 65 520 bytes, or an input of more than 1 048 576 characters on stdin or in a file, `mission_size` (it is never cut), a file that is no UTF-8 text `mission_file`;
    `add` and `remove` change the stored list, make the same change again on a version written meanwhile, write nothing when nothing changes (`record` null while nothing is stored), and refuse a stored list that does not open (`record_unreadable`);
    `history` lists who wrote which version when from the account audit (`GET /v1/me/audit?credential=`), never the content, no version a rotation of `CK` made and none from before a deletion;
    the session of a task gets `orchestrator_only`
- Command: `github accounts`, `github connect --org|--identity|--signing-key`, `github connect --org --app-id --private-key [--client-id] [--installation] [--identity]`, `github primary|remove --identity`, `github default set --org|--wg`, `task create --github-identity`, `task github-identity` (KOR-47, ADR-078)
  - Effect: the GitHub identities like the web client: own accounts opened and checked on this computer, company accounts by metadata only (no client opens them, KM-35) - one whose newest version a revoked agent wrote carries `code` `author_not_writer` and `next` the reconnect into the same record (ADR-082 §9.14):
    `github connect --org <org> --app-id <app_id> --private-key <file> --identity <id>` for a GitHub App (ADR-681), `github connect --org <org> --identity <id>` for any other company record (only the operator's account can still be one);
    a company connection's answered body (`github connect --org` without `--app-id`) is stored only when it is the operator's account (`source` `operator`, ADR-078 §7), sealed under a fresh epoch of the organization's credential key for its devices - a person's token is no company account (ADR-681): any other body is `github_app_refused` with reason `token_company` and nothing is stored;
    that fresh epoch seals no other record again, so while the organization holds its KAS login whose author left (no reader of the key any more), the hub refuses the write and the tool answers `hub_refused` `org_rotate_first` with `org_id`, nothing stored, its `next` the rotation `subscriptions org-rotate --org <org_id>` by an admin who stays (ADR-418 as amended on 2026-12-23);
    defaults and the task's account; `github accounts` prints per workgroup the accounts a task may choose and the one "Automatic" names as the hub computes them (`choices`, E-58); without `--device` every device request goes to the device the hub prefers for its purpose (`GET /v1/me/devices?purpose=…`, the web client's choice; the tool only checks its keys against the verified logs);
    `task operations` names the account and the triggering human (an App by its bot login `<slug>[bot]`); a GitHub App as company account (ADR-681, `agent_platform.githubapp`):
    the tool reads the App's private key file (never printed), signs the App JWT (`agent_runner.github.app.app_jwt`), reads `GET /app` (an App whose owner is no GitHub organization is `github_app_refused` `owner_not_organization`), `GET /users/<slug>[bot]` and the installations (`GET /app/installations`,
    or `GET /app/installations/{id}` per `--installation`) from GitHub (`AGENT_PLATFORM_GITHUB_API_URL`), builds the App form of `contracts/credentials/github.json`, and stores it like a company connection with `app {app_id,slug}` for the hub, without a device; it prints record ID, slug, App ID and installations;
    `github accounts` names such a record `kind` `github_app` with `slug`, `app_id` and its enabled workgroups (`wg_ids`)
- Command: `mailbox list|add|change|release|check|delete|write` **(KOR-74; `write` and the SMTP options ADR-904 S2a)**
  - Effect: the user's mailboxes (ADR-099, `agent_platform.mailboxes`), sealed under `CK`, the password from stdin and never printed; `add`/`change` take the SMTP server of `mail.send` (`--smtp-host`, `--smtp-port` default 465, `--smtp-saves-sent`; `change --no-smtp` removes it; a port or the copy setting without a server is `invalid_argument` `smtp`);
    `write --business --confirm` sets the owner's writing settings (`PUT /v1/mailboxes/{id}/write`, both replaced); a `mail.send` held for the owner's confirmation is listed and decided with `vault held` and `vault decide` (the one hold of both stages)
- Command: `vault list|add|rotate|revoke|policy|vm|confirm|telegram|send|held|decide` **(ADR-904 S1a, `vm` S1c, `confirm` S1d, `telegram`, `send`, `held`, `decide` S2b; held mails in `held` and `decide` S2a)**
  - Effect: the agent vault (ADR-101, `agent_platform.vault`): items of the personal collection (no option; sealed under the user's `CK`), of a workgroup (`--wg`, its `WK`) or of an organization (`--org`, its `OK`), sealed and opened on this computer (`04-crypto.md` §4.4a).
    `add --kind --name [--purpose] [--tag]... [--expires]` and `rotate --id [--expires]` read the item's fields as one JSON object from stdin only, never from the command line, and refuse a body outside `contracts/vault/<kind>.json` before anything is sent (`invalid_argument`, reasons `fields`, `item`, `expires`, `collection`);
    `add --kind login --generate [--username] [--url] [--length 12-256] [--without lower|upper|digits|symbols]... [--symbols S]` reads no stdin, makes the password here and prints only `item_id` (ADR-5285; `invalid_argument` reason `generate`);
    `list` opens every item of the collection and shows name, purpose, tags, kind, version, expiry, revocation and policy - an item whose header, author (personal: the user or the user's own agents, never a device, 04-crypto.md §4.4a;
    workgroup or organization: a writer of the collection in the state of the verified log in which its epoch was the record's epoch, so an item stays readable after its author lost the right or was replaced by a new pairing), signature, key epoch or body does not check is `unverifiable` with its code; `revoke --id` marks the item revoked at once;
    `policy --id [--wg]... [--no-wg] [--task]... [--any-task] [--tool]... [--any-tool]` sets who may use it, what is not given stays - a personal item only for workgroups of the user's private organization - private, created by the user, no other user a member - in which the user is the only member with write access and that has no active write release to support (ADR-904 decision 13;
    the hub refuses others and checks it again at each use: any other member of the organization ends the use); after a rotation of `CK` (`credentials rotate`) every personal item that opens and is not revoked is sealed again under the new epoch as `version + 1` (`vault_resealed`, or `vault_rewrap_error` with the hub's code), and one a replaced agent of the user wrote is re-signed by the actor,
    also under the newest epoch (ADR-082 §9.14; `vault list` names it `author_not_writer` with `next` `agent-platform credentials rotate --force`); `vm --id --task [--minutes] | --off` (ADR-904 S1c, decision 3) releases the item into the work and test VMs of one of the user's tasks for 1 to 480 minutes (default 480) or ends the release (`PUT /v1/vault/items/{id}/vm`;
    `invalid_argument` with reason `vm` for both or neither of `--task` and `--off`, `minutes` outside 1-480; the hub allows it only for a task of a workgroup in which the user is the only writer and no write release to support exists - in any organization for a workgroup's or organization's item, only in the user's private organization for a personal item), and `list` shows the release (`vm`);
    `vm ... --confirm` (ADR-904 S1d, decision 9) switches on the user's confirmation per session of SSH forwarding (`invalid_argument` `vm` with `--off`) and `confirm --id --session` confirms one session of the released task (`PUT /v1/vault/items/{id}/vm/sessions/{session}`); an `ssh_key` item may carry `hosts` (known_hosts lines) besides `private_key`, `public_key` and `user`.
    No command prints a field, also not in an error; none asks for a confirmation of its own (E-11) - the optional confirmation of SSH forwarding is the user's setting.
    `vault telegram --name [--purpose] [--tag]... [--wg|--org] | --id` (ADR-904 S2b) signs in to the user's Telegram account on this computer
    (the program `agent_platform.telegramlogin`, a process of its own that the command starts: the tool never imports the Telegram client library, which the tool in a VM image does not have, key-model.md KM-37) -
    `api_id`, `api_hash`, phone number, then the code Telegram sends and, where the account has one, the two-step password, one per line on stdin, a prompt for each on stderr (`AGENT_PLATFORM_TELEGRAM_DC` `<dc>:<IPv4>:<port>` names another data centre,
    for a test server; a number of another data centre - Telegram's `PHONE_MIGRATE_<dc>` at the code request - is followed there and the code asked for again, and the stored session holds that home data centre;
    a move at the code step ends `telegram_refused` `code`, one at the password step `telegram_refused` `password`, and in both cases the owner starts the sign-in again) - and stores the account as a new item of kind `telegram_account` or as the new fields of one (`--id`);
    a line of the wrong form is `invalid_argument` with its name as `reason`, Telegram's refusal `telegram_refused` (`reason` `code`, `password`, `phone`, `app`, `flood` or `refused`; Telegram's transport error -429 `flood`, -404 `refused`), no connection, a reset or closed one, a time that ran out or another transport or protocol failure `telegram_unreachable`;
    `vault send --id [--confirm]` switches the confirmation per message of `telegram.send` on or off (`PUT /v1/vault/items/{id}/send`); `vault held` lists the sends the hub holds for the user - the one hold of both stages (`GET /v1/me/vault-confirmations`):
    Telegram messages (`subject` `vault_item`) with chat and text, and held mails of a mailbox (`subject` `mailbox`, ADR-904 S2a) with recipients, subject and body - opened from the operation's sealed parameters and verified (`message: null` when none opens);
    `vault decide --operation [--id] [--deny]` sends or declines one (`PUT /v1/vault/items/{id}/confirmations/{operation}`, `{id}` the item or mailbox; `--id` is needed only where one operation is held for more than one of them, else `invalid_argument` `id`) and names its message again
- Command: `host on|off|status|release|confirm|allow|revoke` **(ADR-904 section 4, stage S4a)**
  - Effect: the laptop bridge (`agent_platform.hostbridge`, `agent_platform.hostgate`): `host on [--once]` switches the bridge on at the hub (`PUT /v1/me/host`) and serves until `host off` or the hub reports it off - each long poll (`POST /v1/me/host/poll` with `relay: true`) may hand over one request of the user's own tasks with the whole parameters the session's device sealed for it (kind
    `host.params`), which the hub holds only in its memory and never stores (owner decision of 2026-12-12); the tool opens them as the session device's (`hostbridge.relayed`) and runs them only when their stored form (sizes and SHA-256 of standard input or content, the command's program name with its size,
    SHA-256 and line count) is exactly the `params` of the session's sealed `operation.params` event, verified as the session device's (`eventio.open_item`);
    a bridge older than this rule polls without `relay` and gets no request (the hub ends it `outdated`), a request whose parameters the hub lost at a restart ends `params_lost` (nothing ran) and an answer the hub lost before the device took it `answer_lost` (it ran);
    the tool refuses the known credential tools and stores (best effort, `hostgate.REFUSED_PROGRAMS`, `REFUSED_PATHS`), asks the user on this computer unless a standing permission covers it (on by default: a dialog with the command and Allow/Deny, `osascript` on macOS; elsewhere the program of `AGENT_PLATFORM_HOST_CONFIRMER`;
    none: denied), runs `host.exec` as `/bin/sh -c` in the user's account (timeout, each stream kept to 64 KiB; at the timeout or `host off` the command's process group, every descendant seen and, on Linux, every process still holding its output are stopped, and the bridge never waits past them) or `host.file` (a regular file only, at most 128 KiB;
    a read whose answer would not fit its seal is `too_large`) and answers with the result sealed under the workgroup key (kind `host.answer`, which the hub holds only in memory until the session's device takes it) or a reason of the closed list (`POST /v1/me/host/answer`), never a laptop text;
    `host off` writes the marker `host.off` (a running command or question is stopped at once) and switches the bridge off at the hub (open requests end `off`); a switch off at the hub (`host off` with the agent tool on another computer;
    `PUT /v1/me/host` refuses a browser, `agent_only`) is noticed within seconds by a running command or question (`hostgate.OffWatch`, which also asks the hub right before a command starts;
    only a hub out of reach - no connection, a timeout, a 5xx - counts as on, a refusal such as a revoked agent or a 401/403 counts as off) and at the next poll, and writes the same marker, so `host on --respect-off` (the LaunchAgent) stays off;
    `host on --respect-off` never switches the bridge on (no `PUT /v1/me/host`): with the marker it ends at once, else it asks the hub first (`GET /v1/me/host`) - off there writes the marker and ends, a hub out of reach is asked again after a pause and nothing is served meanwhile (fail closed; with `--once` the command's failure), a refusal writes the marker and ends (Review 2 of #998, defect 1);
    a failure to read the parameters from the hub (out of reach, a 5xx, the rate limit, a refusal) is answered `hub_error` (`upstream_error`), never `unverified`;
    the question shows the whole command, the directory, the size and an escaped start of standard input or of a file's content, every control, invisible or direction-changing character written out, and so are runs of four or more spaces and blank letters (`hostbridge.visible`);
    every operation runs at most once (`host-handled.json`: the ID of each request whose parameters verified, recorded before it runs under the lock `host-handled.lock`, so of two bridges of one account only one runs it, and kept 20 minutes;
    a young ID is never evicted, at 1000 young IDs a new request is refused) and only while its `operation.params` event is at most 15 minutes old and at most 5 minutes ahead; a command's environment lacks the tool's own `AGENT_PLATFORM_*` and `AGENT_HUB_*` variables; `host.file` never touches the tool's state directory; `host status` shows the hub's view and the laptop's gate;
    `host release --wg <id> [--off]` releases the bridge to a workgroup of the user's private organization where the user alone writes (`PUT /v1/workgroups/{wg}/host`);
    `host confirm on|off` and `host allow --task <id> --category shell|files --minutes <1-480>` / `host revoke [--task <id>]` are the user's own settings in `host.json` of the state directory - they live only on this computer on purpose (ADR-904 section 4, the exception of E-50): no hub and no central executor can open the user's computer.
    A LaunchAgent in the user's login session runs `host on` (the guide).
    Stage S4b: `host.applescript` runs an AppleScript with `osascript` from its standard input in the user's home (`hostbridge.run_script`, the timeout, output, off watch and stopping of `host.exec`; the question shows the whole script line by line, each line after the mark `  | `;
    a script that names the keychain, the Security framework, the password manager, a hardware security key, a credential tool or store is refused before the question, `hostgate.refused_script`, best effort);
    `host.browser.navigate|snapshot|click|type|evaluate|screenshot` drive a tab of the bridge's own (kept in `host-browser.json`) in the user's Chrome through the developer protocol the user opened on this computer's loopback - Chrome's switch on `chrome://inspect/#remote-debugging` (the port and path in the profile's `DevToolsActivePort`) or a Chrome started with `--remote-debugging-port` named
    in `AGENT_PLATFORM_HOST_CHROME_PORT` - never another address (`hostchrome`; none open: `no_browser`), with only the `Target`, `Page`, `Runtime`, `Input`, `Fetch`, `IO`, `Network`, `ServiceWorker`, `Browser` and `Emulation` domains (`Emulation` only for the focus emulation of its tab, `Network` only for remote addresses and address spaces, to notice a WebSocket,
    to follow the tab's requests and to bypass a site's service workers, `IO` only for the body of the tab's documents, `ServiceWorker` only for the registrations an operation made, `Browser` only to cancel a download of the tab; no cookie or password store; a snapshot never shows a password field's value;
    never this computer - an address of it, a name that resolves to one or the endpoint's own port: refused for `navigate`, every request of the tab paused and failed while an operation runs, every response of the tab paused as well and one whose name the browser resolved otherwise than the system failed before the page gets it (the loopback as its reported address space,
    or a local network while every address the system resolved for its host is public, such as this computer's own address in its network;
    behind a proxy the browser reports the space as unknown and connects to the proxy, so this check does not apply there), any other response that reaches it all the same ends the operation (behind a proxy that is the proxy's address, so a proxy on this computer ends every operation;
    a response from an own address that is public itself, or of a host the system resolved to a private address, is caught only so, after the browser received it), both closing the tab, while an operation runs every request of the whole browser handed to the bridge at its start, one of a frame that is not the tab's (the owner's other tabs) going on untouched and unkept,
    without a lookup of its name, as soon as the bridge reads it (its responses alike), a tab found there closed - the bridge never stops reading the browser's messages while an operation runs:
    it waits by reading, and the names of its tab's requests are resolved in threads of its own, at most `RESOLVE_SECONDS` (2 s) each, a request whose name is not resolved by then failed, and this computer's own addresses are found before anything is paused (`find_own`, at most `OWN_FIRST_SECONDS`, 10 s:
    not found by then, or the lookup ended with an exception, the operation's result is `ok: false` with `UNFOUND`, `this computer's own addresses could not be found: <the exception's class, or that it did not end in time>`, and the next operation looks again; while they were never found every address counts as this computer;
    Review 1 passes 21 and 22) - so the owner's tabs are not held by the bridge's lookups or waits (measured in a headless and a windowed Chromium during a `type` with `submit`, a `navigate` to a page with four names of 3 s lookups and a first operation whose own-address lookup takes 3 s:
    an owner's page opened during the operation asks its site within about 0.03 s of the same page opened just before with nothing paused - 0.018-0.045 s against 0.015-0.025 s on the test machine, figures that depend on the machine -, one already open pauses 0.061 s at most at a 50 ms beat; Review 2 of #1044 at 3ffb8b6, defects 1 and 2) -;
    no WebSocket at all (a page that needs one cannot be driven in the tab): every document of the tab and its frames gets, before its own script, a script whose replacements the page can neither redefine nor remove but may assign over (writable;
    a page's replacement can only call the bridge's) that makes `WebSocket`, `WebSocketStream` and `WebTransport` throw, every document is fulfilled with `connect-src http: https: data: blob:`, under which the browser refuses a WebSocket before it connects, and one that appears all the same ends the operation and closes the tab;
    no request that outlives its page: the same script rejects a `keepalive` `fetch`, makes `navigator.sendBeacon` send nothing and `fetchLater` throw, and makes `window.open` and `document.open(url, name, features)` open nothing and answer `null` and `documentPictureInPicture.requestWindow` reject, a beacon, a hyperlink's `ping`, a policy's report,
    a prefetch and a request of the type `Other` (the page's icon among them, which the browser neither cancels with the page nor reports as ended, and a `<link rel=preload as=fetch>`) are failed at their request (an `<audio src>` sent no request in headless Chromium 160;
    a request paused as `fetch` or `XMLHttpRequest` before the browser reported its type - a prefetch, under load - waits for that report, at most `REPORT_SECONDS` (1 s), and is failed without it), the endpoints of the browser's own reports (`NEL`, `Report-To`, `Reporting-Endpoints`) are dropped from every response,
    a frame the browser starts in a process of its own without waiting for the bridge (a sandboxed `srcdoc` frame) gets every request failed, seen through the browser's own session (every request of the tab's frames that session sees without the frame's own session having paused it first, unless the frame was attached waiting for the bridge:
    such a frame that moved back into the tab's process - a cross-site frame navigating to the tab's site - is paused by the browser's session only and its requests and responses are judged there with every check of the tab's requests), and so do the requests the browser attributes to a window the tab opened, and the end of an operation waits until every `fetch` let through was answered or ended,
    also one of a window or frame gone meanwhile (a subresource or an `XMLHttpRequest` ends with its document), else the tab is closed but its address and what the session saw are kept,
    so the next operation opens the page again in a new tab under every check - a request kept alive from a document the script did not reach (such as a window opened by a document without it) that is still open then is no longer watched and a redirect of it is followed without the checks; `navigate` and the end of an operation wait only for the load of the tab's own page, never a frame's;
    no page of a site left in the tab between operations (every further document request failed, its peer connections and media streams closed, the page's address kept in the bridge's memory and the tab sent to the bridge's empty page, frozen, its loading stopped, every navigation let through answered under the checks or ended - else the tab closed;
    the next operation that is no `navigate` opens the kept address again under the checks - the owner's question names it - and takes its snapshot again;
    a `click` or `type` then goes on only when the whole page is the one the session saw - the same snapshot text, neither snapshot cut, the same fingerprint of the whole page (SHA-256 of its markup and every form control's value and checked state) and the target's element with the fingerprint seen behind that ref (SHA-256 of its place, value and whole markup) or, for a selector,
    one of the seen fingerprints, all computed in the bridge's own world of the page - else it is refused (`the page was opened again; text typed earlier is gone: take a new snapshot`) with the reopened page's snapshot;
    every click waits until the target's position holds still (two reads 100 ms apart agree, at most 1.5 s, else it is refused with `the target did not hold still: take a new snapshot`), requires the element at its middle to be the target or inside it (else it is refused with `another element covers the target where it would be clicked: take a new snapshot`),
    and reads both again right before the press with the pointer on it, together with the whole page's fingerprint after a reopen - a moved point refuses it with the first of these two texts, another element (an overlay, a layer shown on hover) with the second, a changed page with the text of the reopen - and guards the press:
    any of its events that reaches another element is stopped and the click refused with the second text; these refusals of a click carry the page's snapshot only when the operation asks for one;
    the bridge's tab is a window of its own opened in the background and never brought to the front, and while an operation's session lasts it counts as shown and focused (focus emulation: a windowed Chrome delivers no input to a page it holds hidden, a background tab or a page once frozen);
    a click whose press reached no element of the page is refused (`the click did not reach the page: the browser delivered no press to the tab, nothing was clicked`) and a `type` with `submit` whose Enter did not reach the page is refused (`the Enter did not reach the page: nothing was submitted`), and one whose Enter arrived, undefended, in a text-like `<input>` (text, search, tel, url, email,
    password, date, month, week, time, datetime-local, number) whose form an Enter sends - a submit button, or its only such field - while the form was not sent and the page did not take the Enter over itself (its `keypress` prevented,
    or the click the Enter makes on the form's submit button prevented or stopped before it bubbled) is refused (`the form was not sent although the Enter arrived`) - so a required field left empty, an invalid value or a disabled submit button is refused; an Enter in a `<textarea>` or a contenteditable element adds a line and, delivered, is `ok` - never `ok`;
    the cost: text typed but not sent, the scroll position or a page that answered a form is gone between operations, a form of several fields is filled and sent in one `evaluate` or by a `type` that sends it, a page that changes with every load (a varying order, a token of each load) is refused more often and driven with `evaluate`,
    behaviour that depends on nothing in the page's markup or form state (a listener choosing at random or by the server's time) can still differ between the loads, the sign-ins stay), no camera, microphone or screen capture in it and no fullscreen, picture-in-picture, keyboard lock or pointer lock (a permissions policy on every document, the document's own dropped,
    which a frame's `allow` cannot widen; the script rejects `requestFullscreen`, `requestPointerLock`, a video's `requestPictureInPicture` and `navigator.keyboard.lock` and makes `webkitRequestFullscreen` do nothing), no file saved by it (an attachment or a document the browser would not show failed at its response, any other download of it cancelled as it begins),
    no window of it running - while an operation runs every new page of the browser is attached paused and one the tab or its frames opened (`target=_blank`, also `noopener`, `window.open`, a form) is closed before its first request, the owner's new pages run on untouched -, a document larger than 8 MiB failed before it runs (its body read in bounded parts),
    a connection to the browser lost during an operation failing closed (connected again at once, the tab and its popups closed first), every popup of it closed after each operation, the tab and its popups closed at `host off` and when the bridge starts or stops; no user gesture for `evaluate`, no proxy for the connections to the endpoint;
    no worker started by the tab - every document it loads gets `worker-src 'none'`, frames in processes of their own attached before they run and given the same checks, a service worker registration that appears during an operation for an origin the tab loaded unregistered as a backstop, the tab's requests bypassing the site's service workers, no worker of the owner ever closed);
    the categories `applescript` and `browser` join `host allow`.
    The agent of a platform session (a hosted orchestrator or hosted session) never switches, polls, answers or releases (`403 personal_agent_only`): only the user's personal agent tool is the bridge.
    Errors: `invalid_argument` (reasons `wg`, `task`, `category`, `minutes`), `state_damaged` (`host.json`).
    The hub's long poll `POST /v1/me/host/poll` (held up to 20 s) has a higher maximum with that reason ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md))
- Command: `diagnose [--task <id>]`
  - Effect: why a task does not start: device, assignment, model access, credentials (incl. expiry; the subscription logins of every provider, a finding only while none of them can be used; an expired one can be used only when a device renews it: an `oauth_login` with its refresh token), last transition, with `reason` and `next` from fixed lists;
    the logins are judged over every own record, listed or not: one with a valid login that serves a session (as the one of the own sessions or by its use) leaves no finding, a login whose record is only measured is `claude_unused` or `openai_unused`, whose `next` is `subscriptions use` and whose `subscription_ids` name the records, also those the list leaves out;
    here, in `status` and in `subscriptions list` the use the hub mirrors of a record that seals none counts only when the list, read again after the record was opened, still names it and the record has the same signature after that;
    whether a record is the primary one, which decides the use and the name shown, is likewise what the hub answers with the opened record, never the list row read before;
    a running task is `session_start_stuck` while its newest session has waited more than ten minutes in its start,
    and `prompt_undelivered` while its queue (`GET /v1/tasks/{task}/queue`) holds a prompt for a session that runs no turn (`idle`, `suspended` or `resuming`, by the row's `session_id` among the task's sessions)
    that the hub marks `undelivered` for the reason `not_taken` or `session_paused`,
    or that has waited more than two minutes while its device is online and its session does not hold its prompts on purpose -
    a follow-up behind a running turn (`session_working`), an offline device (`device_offline`),
    a session that holds its prompts on purpose (its `state_reason` `credit_exhausted` or `budget_exceeded`,
    a wait or hold the task's attention record names with the reason `quota_wait`, `quota_choice`, `urgency_hold` or `credit_empty` and the session as `ref_id` - the hub's `wait_until`, which the session rows do not carry -,
    or the task's `urgency_hold` naming the session,
    which the hub marks `session_held` after five minutes and never hands to a next attempt) and the other reasons are no finding -,
    and `session_resume_stuck` while one of its sessions has been `resuming` for more than ten minutes, also when no prompt waits (ADR-1495 section 7, addendum of 2026-12-26);
    a task whose turn the model provider refused is `task_continues` with the `retry_at` of the next try, or `task_needs_person` when nothing continues it, each with the `cause` (the reason of the stop, null when unknown; `model_access_unavailable` while a subagent waits for an access that does not exist) and never healthy (ADR-4686);
    then the task's attention record decides, each finding with the record's `since`:
    `task_waking` for `wake_pending`, `task_wake_unknown` for `wake_unknown` and `task_wake_undelivered` for `wake_undelivered`, the last two not healthy (ADR-4685),
    `task_confirmation` for `confirmation`, not healthy: a send of the task waits until a person confirms it (ADR-4759),
    and its own name for `pulls_unheard` (its computer is silent, so the state of its agent is unknown) and `pulls_unfinished` (the platform's wakes changed nothing), both not healthy (ADR-1517 section 10),
    and likewise its own name for every reason why the hub cannot prove the end of a resting task, none healthy (ADR-4681 section 9):
    `ended_early`, `end_unchecked`, `result_unread`, `pull_missing`, `terminal_open`, `files_unsaved` and `files_unknown`;
    else the state of the task decides (ADR-4759): `task_running`, `task_pending` and `task_starting` with the `waits`, `device_silent` or `test_unreported`, of which only the first is healthy;
    a resting task is named by what the hub does next with it (`hub_next`, ADR-4783): `task_idle`, healthy, for `nothing` and from an older hub, else `task_continues`, `task_needs_person`, `task_merges`, `task_watches_pull` or `task_unknown`, none healthy;
    a task that works or waits is `task_needs_person` as well while its record asks a person, and `task_unknown` while the device its wait depends on is silent;
    the reason `model_quota_exhausted` alone holds nothing: it stays on a `suspended` session after the hub lifted its wait (2026-12-19);
    a task that neither failed nor is closed nor names the reason it waits for is `session_start_undecided`, before any other finding of it, while one of its sessions has been `requested` for more than 30 seconds although an online device has it, or while its main session has no device and names no reason;
    an automatic attempt (the task's reason `recovering`) counts likewise from its time on (`recovery_not_before`);
    `starts_unmeasured` (check `platform`, also without `--task`) for a platform admin while the alert rule `agent-hub-start-unmeasured` fires: the hub no longer looks for such starts (08-monitoring.md section 4);
    `access_decisions_late` (check `access`, also without `--task`) while `access_decisions` of `GET /v1/me` names a decision open for more than 60 seconds that has not failed: the platform is late with the live sessions' subscriptions, no start waits for it (ADR-818 section 6)
- Command: `models [--org]`, `task model --task --model <model_id|default>`, `task create|start --model`, `window new --model` (ADR-641)
  - Effect: the task's model: `models` prints the hub's one list (`GET /v1/orgs/{org}/models`; without `--org` the only organization, else `org_ambiguous`): the default of the settings, every model of the list with label, `model_id`, its `provider_family` as the hub names it (null when the hub names none or a malformed one;
    ADR-1027 §4), `retires`, context window, output limit, list prices and per access (`subscription`, `operator`, `api_key`, `platform`) whether it offers the model now and why not (`not_offered`, `no_access`, `quota_used_up` with `until`, `not_preferred` when the access preference does not use that access, `dfx_setting` when the fallback settings bar that DFX access, each also as a sentence;
    for a model of a family other than `claude` and `openrouter` the sentences of `subscription` and `api_key` name the own subscription and the own API key of that family), the hub's result for a picker per model (`state`, `until`, `selectable`, passed on as the hub names them, KONZEPT E-58), and the `withheld` models with their reason (`verified_organizations_only`, `retired`);
    malformed rows are left out.
    `--model` sends `model_id` with `POST /v1/tasks` (`task create`, `window new`; the desktop program sends none, E-56) or, for `task start` of a captured task, `PUT /v1/tasks/{task}/model` once the first prompt is prepared and before it is sent;
    `task model` is that `PUT` (`default` sends null: the settings' default), by the task's owner only - the hub's `403 forbidden` for everyone else, also every other writer of the workgroup, is shown with the reason `task_owner_only`.
    An outdated device refuses no choice of a model: the hub runs the task only on a device that announced `task.model`, and while none does the task waits with the reason `device_outdated` (ADR-641 §2 as amended 2026-12-12).
    The tool holds no list of models and checks only the form of a model ID (`invalid_argument` `model_invalid`); the hub's refusal `params_invalid` at `/model_id` becomes `invalid_argument` `model_unknown`, whose next step names `agent-platform models`.
    `task show` and `task list` carry the task's `model_id` (null: the default), `task show` also the model the main session runs on (`main_session.model_id`) and its binding (`main_session.binding`, ADR-791: `{family, model_id, text}` as `session show` names it, null while unbound)
    `task show` also carries `urgency_hold` (`agent_platform.urgencyhold`; ADR-1148 §7; absent while the hub's switch `urgency_quota_pause` of `src/agent_hub/features.json` is off, or the hub's value is malformed): the hub's fields of `GET /v1/tasks/{task}` with `raise` and `text`.
    `raise` is the command that always lifts the hold, `agent-platform task edit --task <task_id> --urgency urgent`.
    The hub's `urgency` and `threshold` are the task's current urgency and its threshold, the one that decides the release, also after the urgency changed during the hold (the ones the session was held at stay in the hub's row and audit).
    The hub ends the hold at once only with the raise itself, when the figure reaches the new threshold at that moment, or for `urgent`; a figure that reaches the threshold later ends it after the minimum hold of 15 minutes, and a lowering never ends it (ADR-1148 §3).
    `text` says since when and at which urgency the task is paused, the threshold of that urgency for the free subscription quota of its organization (of the second variant where the hold is in it), and the figure now with the time of its reading or that none is measured;
    then that it continues by itself once the figure is at the threshold or above and the pause has lasted at least 15 minutes, and that raising the urgency lifts the pause at once when the figure reaches the new threshold, and always with `urgent` (the command).
    It never says that the figure is below the threshold: a hold stands for its minimum time also at the threshold or above.
- Command: `task create|start --handling session|orchestrator`, `task capture --handling todo`, `task handling --task --handling`, `org task-handling [--org] [--set NAME=VALUE]` (ADR-1012 §5)
  - Effect: how a task is handled (`agent_platform.handling`), behind the hub's switch `task_handling` of `GET /v1/config` (asked once per command, before any request to a route of the feature, as work management asks;
    while it is off every one of these ends as `hub_refused` `task_handling_off` and `task show|list|overview` name no handling): `--handling` is checked first (`invalid_argument` `handling_invalid` with `allowed`), `task create` and `task capture` send it as `handling` of `POST /v1/tasks`, `task start` sends `PUT /v1/tasks/{task}/handling` before the model and the first prompt;
    without `--handling` none of the three sends a handling or reads the preselected one: the hub gives a new task the organization's preselected handling (`session` for `todo`) with its role model, stores a captured task as `todo` and starts a to-do at its first prompt as `session` with its role model, and a handling chosen before a start stays;
    `task handling` is that `PUT` (`409 conflict` `running`/`started`/`closed` as `handling_running`/`handling_started`/`handling_closed`, `403 forbidden` `orchestrator`/`analysis` as `handling_fixed` with `fixed_for`); the rows of `task show`, `task list` and `task overview` carry `handling` while the switch is on;
    `org task-handling` reads `GET /v1/orgs/{org}/task-handling` (`settings`, `defaults`, `stored`, `set_at` and per value a line saying where it applies) and with `--set` sends every value with `PUT` (the unchanged ones from the read; a model only by its form here, the hub's `params_invalid` at the field as `model_unknown` with `field`; `403` as `not_admin`);
    its `default_modes` (`none` or `coordinator`) are the working modes `task create` names besides the given ones, unless `--no-coordinator` is given; a failed read of it never fails the creation, which answers `warning` `default_modes_unread` (ADR-1417 addendum "The default is a setting")
- Command: `task create --todo TEXT`, `task capture --todo TEXT` (repeatable; docs/platform/pull-request-records.md, "How the to-do list is built"; DFXswiss/agent#2402)
  - Effect: the first to-dos of the new task (`agent_platform.ordertodos`), checked before any request: at most 20 (`invalid_argument` `todos_limit` with `limit` and `given`), each 1 to 300 characters (`invalid_argument` `todo_text` with `position` from 1).
    Then, only with the option, the hub's switch `task_todos` of `GET /v1/config`: while it is not true the command ends as `hub_refused` `task_todos_off` before anything is written; without the option nothing is asked and the request is the one of before.
    Each text is sealed here as the event `task.todo` of the new task (`ref` a new UUIDv7, the to-do's ID; author the signing identity, the agent where it has its own) and sent as `todos` of `POST /v1/tasks` in the order given.
    The events are sealed once per command: every send of that body again (the signed client's repeat, `task create`'s send without a mode only a default named) names the same pairs of to-do and text event in the same order.
    A new command with `--id` seals anew, the hub answers `id_conflict`, and the task the first attempt created is the answer (`existing`); the answer names `todos` (`todo_id`, `text_event_id`) in their order.
    `todo list` reads a to-do of origin `order` only from the event its `text_event_id` names (the hub's answer of every to-do, DFXswiss/agent#2412), with the to-do's `ref` and its `created_by` as author; for an event that does not open, or an answer without `text_event_id`, `text` is a sentence that says so (`text_state` names the case), never the text of another event and never null.
    A to-do of origin `review` reads its finding's own text, or the summary of the review when the finding has none, from the `review.verdict` the hub names in `review_texts` (DFXswiss/agent#4476).
- Command: `task list|create|prompt|show|follow|close|operations|overview|charges|usage|github-identity|model-consent`, `task overview|list --order tokens|value|core_time|memory_peak|runtime|equivalent`
  - Effect: `usage --task` (ADR-477): what the task consumed (`GET /v1/tasks/{task}/consumption`) plus the work VM and Mac runtime and the test runs with their waiting and run time and the stored jobs with their run time from the task's sealed events (`machines`;
    since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) the runtime of the work VMs is the measured one, and `machines.jobs` holds only the jobs stored before, with `jobs_note` saying so;
    a run's cores and memory from the hub's `sizes`), the reserved capacity as the hub's `vcpu` and `memory` quantities of the USD equivalent (`total.equivalent.resources`), and the USD equivalent at market prices; per session also the subscriptions that served it, named with their provider as in `session show` (ADR-103 §5);
    `--order` by a consumption figure lists the largest first with the six figures per row (`core_time` and `memory_peak` null when never measured, last).
    The category `stalled` (DFXswiss/agent#1258, `agent_platform.stalled`) is found by the person's own client, never by a device or the hub (ADR-820):
    an `idle` task whose main session is `idle` or `suspended`, whose attention record names the situation `result`, `merge` or `pull` (or no record),
    that has no `human.question`, `human.approval` or `person.request` that is not final, no question the hub keeps open and no task captured by its `person.request` that is not closed (only from before 2026-12-27: no session records one any more, ADR-2911),
    and either an own operation that is not final (`operation`) or a newest main-session text whose last three lines announce further own work
    (`announced`, English and German phrases such as "I'll continue once", "waiting for", "ich warte auf",
    and "once ... finishes" or "sobald ... fertig" only in a sentence with a first-person subject - I, we, ich, wir -, so "Auto-merge merges it once Review 2 passes." is none;
    a wait on the reader, where "once", "when", "after", "then", "sobald", "wenn", "nachdem" or "dann" is followed by you or your -
    du, dich, dir, dein..., euch, euer..., and Sie, Ihnen, Ihr... only capitalised; a lowercase ihr or sie also means its, their or they and is not the reader -, is none either).
    A subagent is no reason: an idle task never has a working subagent, and one left over idle is no further own work.
    Only `--overview stalled` of `task overview` and `task list` checks for it and lists that category alone
    (the hub is asked for `idle` tasks only, nothing of `stalled` is sent to it; a saved view does not take it);
    a plain list or overview makes no extra read and carries no `stalled` field.
    Each listed row carries `stalled` `{reason, said?, next}` with the next step `agent-platform task prompt --task <id> --text 'continue'`, the answer `stalled` (the count) and `stalled_complete`:
    false when a candidate was left unchecked - more than 20 candidates, checked in the list's order (`--order`, newest activity first by default),
    or a read of its check that the hub refused or answered badly (404, 429, 5xx, `response_invalid`), which never fails the list.
    Every other category is unchanged.
    Tasks sealed and opened on the user's computer like the web client (`task.meta` with the derived title and `prompt` under the workgroup's current epoch, signed by the identity; reading runs the reader checks and opens with the user's own workgroup key; `--text -` reads stdin;
    the chat includes the work VM runs and states and the guest's `session.error` events, and folds the `waiting` status events of held operations into one card per reason and addressee (`for_user`, else the task owner) with its state and, for that person, the next step:
    `github connect`, or for a repository the connection does not reach (`github_access`, KOR-65) the `action` and the link (`url`) of the one step (install the GitHub App, request an organisation's approval, authorise SSO, create a token, open the repository) (ADR-066); `show` gives the task's runtime;
    `follow` returns the new chat events after a position and `next_after` for the next call, waiting up to `--wait` seconds for the first), the operations with their verified events, the overview of every readable workgroup, the task's charges per session (`GET /v1/tasks/{task}/charges`, KOR-31);
    `model-consent`: the task may continue on DFX access while its owner's own subscription is used up (`POST /v1/tasks/{task}/model-consent`, the card `quota_choice`, ADR-081 §5)
- Command: `mission claim take|renew|handover|release|show [--minutes] [--to] [--to-agent]`, `mission lead set|handover|end|list (--task <task_id>|--pr <owner>/<name>#<n>) [--until|--hours] [--to] [--to-agent] [--force]`, `mission watch add|remove|list [--task <task_id>]` **(ADR-2807)**
  - Effect: who runs the passes of the user's orchestrators, who leads which task or pull request until when, and which tasks the passes watch (`agent_platform.missionclaim`); `--as <name>` on every command, or `AGENT_PLATFORM_LEAD`, names this session among them; a refusal is `hub_refused` with `reason`, `holder` and `until`
- Command: `mission passes show|pause|resume` **(ADR-2807)**
  - Effect: the state of the passes the platform starts for the hosted orchestrator, why they stand still and until when, the last and the next one; pauses and resumes them (`agent_platform.missionclaim`)
- Command: `pr list --wg|--task|--org [--all] [--unknown] [--no-status] [--fresh] [--by-person]`, `pr show <url|owner/name#n> [--wg] [--no-status] [--fresh]`, `pr who <url|owner/name#n>` (ADR-930), `pr responsible <url|owner/name#n>` (PR-LIST-OPEN:
  the responsible task - the one whose session created or adopted it, else a device's link, else a person's link - with number, title and link, and the responsible person - its assignee, else who opened it, the first signed `task.meta` author that is a person or an agent account resolved to its person, else `person_error` instead of an unknown person - and the other tasks below it,
  from the one read of `GET /v1/me/pr-involvement`, never a device or GitHub; `linked: false` when no task of a readable workgroup is linked), `pr link <url> --task`, `pr unlink <url> [--wg]`, `pr fix-conflicts <url> [--task] [--wg] [--anyway]` (KOR-48, ADR-084), `pr auto-fix <url> [on|off] [--wg]` (ADR-1088),
  `pr same --wg [--dry-run]` (contracts/changes/PR-LINK-SAME.md, `agent_platform/prsame.py`): reads the workgroup's open links and those of unknown state (`state=open`, `state=unknown`; `pr name` reads the same), opens each body with the user's key of its epoch, and names the tags of every pull request with more than one open link (`POST .../pr-links/same`); `--dry-run` only prints them.
  - Effect: pull requests linked to tasks like the web client (`agent_platform/pulls.py`, `pullstate.py`): the index rows (`GET /v1/workgroups/{wg}/pr-links`, paged; `list` asks only for the open ones, `state=open` - of a workgroup the counted link of each open pull request, PR-LINK-SAME -, and `--all` for every link - contracts/changes/PR-LIST-OPEN.md;
    `--unknown` asks for those whose state the hub does not know, `state=unknown`, and every link carries `link_state`, `link_state_reason` and `link_age` as the hub stored them, null from an older hub, contracts/changes/PULLS-LINK-STATES.md;
    `list` names its tasks from the list's `titles` - the newest stored title of each listed task, verified once and then taken from `titles.json` of the tool's state while that event is unchanged (`--fresh` verifies again;
    a hub without `titles`: every title event of the workgroup, `--task` only its own) -, answers from the hub's stored state alone, also with `--fresh`:
    a merge state the hub does not call current is printed with `state_current: false`, a pull request without a row has `merge_state` null) opened with the user's key of each row's epoch (`crypto.context.open_pr_link`, which binds the body to the workgroup, epoch, tag, task and origin and recomputes the tag;
    a row without `sealed` is `details: unavailable`, one without the key `locked`, one that does not verify is left out and counted); a pull request found by its tag under every epoch the user holds; `show` reads every such tag in one read, `GET /v1/me/pr-involvement` (ADR-930;
    a hub without that route: `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` per tag), and adds `involved` (ADR-650): every task and session that took part in it with its roles and times - the sessions of each task with `kind` `main` or `subagent`, the commits of a push, review numbers, a push after a review, the task's `number`,
    `title` (from the newest `task.meta` event the hub sent) and `person` (the person behind the task's owner with their verified profile name, `verified` when the organization's log confirms the owner; null from an older hub), `unread` the workgroups the hub says the user does not read - and, without any platform task, `platform: false` with a `note` that says how a person links it;
    `who` (`agent_platform/prwho.py`) answers from the same read without `--wg`: `creator` (the task whose session `created` or `adopted` the pull request, with number, title, state, person and the creating session), `others` (every other task with its roles and sessions), `answer` (one plain sentence), `unread`,
    and for a pull request no platform session made `github_author` `{login, error}` from GitHub's public `GET /repos/{owner}/{repo}/pulls/{number}` without a credential (`error` `not_found`, `rate_limited`, `response_invalid` or `unreachable`); `fix-conflicts` records the person's request as the task's `asked` row;
    `link` under the current epoch with `origin = user:<user>` after that lookup (an existing link is reported with its task, never moved), `unlink` of the person links only; every link with the hub's `outcome` and `outcome_at` as served (contracts/changes/PR-LINKS.md;
    a link the hub knows as merged or closed is not read: its `merge_state` is that outcome, `state_source: hub`, and `fix-conflicts` refuses it with that `reason`);
    the state of every other link comes from the hub alone, never from a device (ADR-1316 work package P2, `agent_platform/pullstate.py`);
    for a core repository it is the summary of the link's organization (`GET /v1/orgs/{org}/pulls/summary`: the core repositories the hub keeps, each with the hub's reader `ok`, `throttled` with `reset_at` or `not_configured` and its `read_error`) and the hub's row of the pull request;
    the row (ADR-1137: `pull`, `merge_state`, `state_current` = `mergeable_current`; `list` reads the open rows of a repository a page at a time, `GET /v1/orgs/{org}/pulls?repo=`, every other one by `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`; `show` without a link reads in the organizations of its tasks, of `--wg`, else of the user);
    for a covered repository - any other repository of a GitHub owner whose webhook reaches the hub - `list` and `show` read the hub's stored states (`GET /v1/orgs/{org}/pulls/states`, every page once per organization, `ShownStates`), which hold the open pull requests alone;
    their rows are `display_only`: such a repository is no core one, `repo overview` does not list it, and `pr merge`, `pr ci-start` and `pr fix-conflicts` treat it as one the hub does not keep;
    `list --org` (the open list and `--all`, not with `--no-status`) adds `without_task`, the open pull requests of the core and covered repositories that no task is recorded for and no listed link names, each `{org_id, repo, number, url}` with the state fields of a link;
    and `without_link`, the open ones whose row names a task the caller reads and that no listed link names (the hub recorded the task from the title alone), each `{org_id, repo, number, task, url}` with the same state fields, so that no such pull request is missing from both lists;
    it also adds `unread`, the repositories whose pull requests may be missing or old, each `{org_id, repo, read_error, read_at}`: one the hub cannot read (`archived`, `not_installed`, `forbidden`, `alias_unmapped`), one whose newest read failed (`read_failing`) and a covered one it has not read completely yet (`not_read_yet`, `read_failing`, `budget_pause`);
    beside it stand `unreadable_total` and `pending_total`, the numbers of the repositories the hub cannot read and of those it has not read completely yet, which the hub says to every member (null from a hub without the states route), while it names the covered ones of them to an admin only;
    `not_kept` remains for a repository that is neither a core nor a covered one, for a covered one toward a hub without the states route, and toward anybody but an admin of the organization for a covered one the hub cannot read, or not yet, and holds no row of the pull request for (the hub names such a repository to an admin only);
    `no_row` says that the hub keeps the repository but shows no row of that number, as for an ended pull request of a covered one whose link has no `outcome`;
    every state says `state_source: hub`, carries `hub` and `state_line`, and `status_error` names what the hub could not read (`not_kept`, `no_row`, the repository's `read_error` or its reason in `unread`, `throttled`, `not_configured`, `failing`);
    `--fresh` reads nothing more (the hub has no read on request) and adds the note `fresh`; the kept `watch` and `untold` (ADR-608) are shown as served and decide no state;
    `fix-conflicts` sends the fixed platform instruction v3 without its reason line (ADR-1088 section 9, from `agent_runner.github.fix_instruction`) as an ordinary prompt to the linked task,
    only for a conflict in the hub's row unless `--anyway` (`pr_no_conflict` with the merge state, `pr_state_unavailable` with the `status_error` and `state_line` when the hub holds no row; the same text as `web/src/core/pulls/instruction.ts`, a test compares both);
    while the hub has `auto_fix_conflicts` on (`features` of `GET /v1/config`, `agent_platform/autofix.py`), `list` and `show` read the auto-fix of the pull requests of the opened links by repository and number, per organization of the links;
    the read is `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<n>` (`#` as `%23`, 1 to 50 times, `org:member`), whose items name each pull request in lower case in the order asked;
    every opened link then carries its pull request's `auto_fix` (`setting`, `effective`, `state`, `reason`, `last_ordered_at`, `order`, `step`), `auto_fix_line` and `auto_fix_step`, null for one the hub's central state does not hold, for a locked link and while the feature is off;
    `show` carries the same three fields for the pull request itself;
    an `auto_fix` of another form is null and counted as `auto_fix_unverified`, an answer that names other pull requests is `response_invalid`, and a read that fails is `auto_fix_error` with its code and stands in `not_read`, which leaves `ok: true`;
    `auto_fix_step` is the step that unblocks a blocked state, `{reason, text, url}`: the reason of the hub's `step {reason, url}` (else of the state), the tool's fixed text of that reason and the hub's link in the clear as it is (for a fork the GitHub App's install link);
    no read names anything to the hub for the hub to read GitHub, because the hub reads GitHub itself;
    `auto-fix` names the pull request in each organization of its links (`pulls`, each `{org_id, pull, auto_fix, auto_fix_line, auto_fix_step}`, with the found `links`): without a setting by the read, with `on` or `off` by `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix {setting}`;
    that `PUT` is allowed to a person with `wg:write` on the workgroup of the pull request's newest task link and to an admin of the organization while no task is linked, and a session's is `forbidden`;
    a pull request the hub's central state holds in no organization of its links (a read with `auto_fix` null, or `404`) is `hub_refused` `auto_fix_not_kept`, an answer of another form `response_invalid`, and a pull request without a link `pr_not_linked`;
    while the feature is off it ends as `hub_refused` `auto_fix_conflicts_off` before any other request;
    `task follow` asks for the chat kind `pr.fix_instruction` only while the feature is on and gives each such event its `line` ("agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for owner/name#n: head ..., base ... at ...", null for a body of another form);
    `list --by-person` (`--wg` or `--org`, `pr_by_person`, contracts/changes/PR-STALE-BY-PERSON.md) reads no link and no state: per workgroup `stale` and `people` `[{person_id, name, count}]` from the hub's `stale_people` of one read of one row, `name` from the member directory (null for a person it does not name), and `people` null when the hub sends none;
    together with `--task`, `--all`, `--unknown`, `--obligations`, `--fresh`, `--no-status` or `--wait` it is refused as `invalid_argument` with the reason `by_person`
- Command: `session show|stop|interrupt|terminal|workvm --session`
  - Effect: a session with transitions, usage, VM and children, its runtime and whether the hub reaches its device, a stop or interrupt that has not taken effect in time with its reason (`undelivered_control`, CONTROL-DELIVERY), why it runs on its subscription (`subscriptions.decision`, ADR-818 §8:
    the hub's newest decision - the chosen subscription named as `subscriptions list` names it, its figure "net free" as `subscriptions summary` writes it, the other candidates with their figure or the reason they were excluded, and `text`, the line of the session's page;
    the chosen subscription and each candidate carry `address_fallback` beside `title` as the rows of `subscriptions summary` do, and `text` puts `[address_fallback: token_unreadable]` behind such a name, the one addition to the page's line;
    nothing is computed in the tool), its model binding (`binding`: the provider family `claude` or `openrouter` and the model it runs for its whole lifetime, with a sentence; null while it is not bound; ADR-791), the subscriptions that served it (`subscriptions`: each named as the user may read it, with its `provider`, `now` the one in use or `none` with the access, `unattributed_tokens`;
    ADR-103 §5), its control, the terminal output as text, and its work VM (KOR-29, ADR-059: state, size, runtime of the session and the task, runs)
- Command: `whiteboard list|history|add|edit|delete`
  - Effect: whiteboard entries of an organization, workgroup or task, sealed on this computer
- Command: `billing --org`
  - Effect: the organization's credit (KOR-31, ADR-062, `GET /v1/orgs/{org}/billing`): balance, `exhausted`, `billing_active`, the customer prices of the price list in force, the credit history and the consumption per day and per workgroup; read only, there is no top-up
- Command: `market-prices --org`
  - Effect: the market prices of the USD equivalent (ADR-477 section 7, `GET /v1/orgs/{org}/market-prices`, admins): per resource unit, price, source (provider, product, region, address of the price list), read day and valid-from, and the price in force; read only (the operator adds a price with `agent-hub consumption price add`)
- Command: `community status|key|serve|messages|post|delete|mutes|mute|unmute`
  - Effect: the Community (KOR-26, `14-community.md`, ADR-069): join and state; the key flow of `14-community.md` §4.2 on this computer (create epoch 1, open the self-wrap, or a key request whose one-off X25519 key stays in `state.json` until a holder's wrap is opened, checked and replaced by the self-wrap; a wrong wrap is rejected; `key --wait`); serving open requests of others;
    messages verified under the authors' pinned identity keys and opened with the key (what fails a check carries no content), the read position; posting (name and text cleaned and checked like the web client; a post refused with `429` names `retry_after` and is sent byte for byte again); deleting own messages; muting as a moderator;
    `mutes` says when the hub's list is cut (`truncated`), and `--before` and `--limit` read it page by page with its total
- Command: `message send|reply|list|read`
  - Effect: direct messages between members of an organization (ADR-1050 C7, `03-api.md` §4.12a; only while the hub's `features.direct_messages` is true, else `hub_refused` `direct_messages_off` before anything is sent):
    `send --org --to --text` seals the text on this computer under a fresh key wrapped to both persons and their active agents in the organization's verified log and signs it as the actor (a `409 conflict` `readers_changed` reads the log again and seals once more); `reply --message --text` answers the other person of a message;
    `list --org [--with] [--before]` the conversations with the hub's unread counts, or one conversation with every message verified and opened (what fails a check carries no text); `read --org --with --until` marks as read.
    The MCP server (`mcp`) offers `send_direct_message` `{org, to, text}` or `{reply_to, text}` for the same commands
- Command: `notifications list|read`, `quotas`, `monitoring`, `audit`
  - Effect: the user's notifications, subscription quotas (with `unreadable_since` when the subscription refuses the read; `quotas --org`: the model access of an organization – the own subscription with its next release, whether the organization may use the operator's pool, DFX access, ADR-081 §6), monitoring of devices, VMs, sessions and work VMs, account and org audit (with the chain check;
    `--on-behalf-of USER` and an `actor_text` "Main agent <name> #42 on behalf of <person>" / "Subagent #42.1 of <name> #42 on behalf of <person>" for the actors `main_agent`/`subagent`, KOR-52, ADR-095 §4)
- Command: `agents confirm --link <connect link> --code <agent code>`
  - Effect: §5.5 step 5: an orchestrator confirms a remote pairing of a further one, on an account with a passkey with its own signature (ADR-5003);
    returns `agent_id` and `return_code` for the new agent and keeps its own state (both stay active, ADR-432); `pairing_failed` (`pairing_mismatch`, `agent_code_mismatch`, `agent_outdated`), `not_own_account` (also `access_unproven`: its certificate names no full access)
- Command: `agents access --id <agent_id>` (repeatable)
  - Effect: the agent that holds the identity of an account without a passkey states the full access of the account's other agents (ADR-5003 section 9): `agent_access {subject, access: full}`, signed by the identity, in every organization whose log names the agent without full access;
    the hub takes it only for an active local agent or hosted orchestrator of the same user, audits it as the agent's act and tells the user;
    returns per agent `stated`, `already` and `missing`, and `unread`, the organizations whose log was not read (an agent is `missing` only when every log was read; a hub that does not answer is named `hub_unreachable` or `hub_timeout`, never `not_found`);
    `not_own_account` (`identity_not_held`) for an agent with a key of its own, `partly_refused` where an agent stands in no log or an organization refused;
    the statement is made once: before every writing command the agent that holds the identity states it by itself in a log that names the agent without a kind while another log of the account states its full access (`stateaccess.carry`, `upkeep.agent_access`), so an organization founded or joined later needs no second run
- Command: `passkey list|remove|add`, `recovery new`, `agents list|revoke`, `platform invite|list|revoke`, `security`
  - Effect: the account's security: passkeys (`add` opens the settings page), a new recovery code, the agents, platform invitations (inviters), the web build check
- Command: `agents people|list --org|show|rename`, `task list --by-person`
  - Effect: main agents with names (KOR-52, ADR-095 §§1, 2, 5, 7): per person the open main agents of an org (`GET /v1/orgs/{org}/people/agents`), one person's main agents with handle `#<number>`, name, state, GitHub identity and subagents (`GET /v1/orgs/{org}/main-agents`), a task's agent tree with handles, purposes and identities, renaming as a sealed `task.agent_name` (checked here:
    1-80 characters on one line, `wg:write`), the workgroup's tasks grouped by the responsible person; task rows print the main agent as `<name> #<number>`
- Command: `guide [--topic T]`
  - Effect: prints the short start for AI agents shipped with the tool (KOR-63, E-26), or the sections of the full guide whose heading matches `T` (`all`: the whole guide); `topics` lists them
- Command: `search <words>`
  - Effect: at most five commands for the words (English or German), best first: purpose, usage, example, usual next step, all from the command tree (`commands.Doc`, KOR-63); no hit gives the command groups and the guide's topics
- Command: `mcp`, `install-connector`
  - Effect: a local MCP server over stdio with the tools `search` and `run` (one command of the tool, in process: same keys, rights and audit marking; no code, no shell) for chat programs without a command line, and its entry in the chat program's configuration (KOR-63)

Commands whose output grows with the data take `--limit N` and `--fields a,b` (`commands.trimmed`, KOR-63): the
result's lists keep at most N items (the last ones for `task show` and `session terminal`, whose text keeps its
last N lines), their objects only the named keys; a cut list is named under `limited`, and `next_after` of
`task follow` moves behind the last event returned.
`audit` asks the hub for no more rows than `--limit` names (at most 100, also without the option), so nothing is cut and its `next_before` goes on behind the last row read; the cursor is kept for a page with fewer rows than asked for, even none, because more may follow.
Without the options the output is unchanged.

No command holds the whole chat of a long task (HOT-29): `task show` reads only the newest chat events from the end
of the chat (`--limit`, default 200) and names `next_before`, which `--before` takes for the older ones; `task wait`
reads the chat page by page for the pull requests and its answer, the newest output, from the end.
The answer of `task wait` is the newest output of a main session, never a subagent's.
A task that waits after a turn is waited for until its main session's final message of that turn (an output whose `stop_reason` does not hand the turn on to a tool) reached the hub, at most 300 seconds.
When that message did not arrive in time, `timed_out` is true.
`task wait` names `agent_state`, `agent_reason` (the record's `reason`: for `pull` what the pull request lacks) and `next_action` of the task's attention record, as `task show` does.
Both also name `agent_since` (the record's `since`), `stands_since` (since when nothing of the task has worked), `wait_until` and `hub_next` (what the hub does next, ADR-4783) as the hub sends them, null from an older hub.
`task show`, `task wait`, `task list --state` and `status --attention` also carry `pulls_unfinished` true of a failed task whose wakes for an open pull request are used up, and `diagnose` names it after `task_failed` (ADR-1517 section 10).
A task that no longer works (`idle`, `waiting`, `failed`, `closed`) and whose record waits for a person's answer (`next_action` `answer` or `approve`: an open question or approval, ADR-076 addendum 2026-12-14) has settled at once and is not held for the final message of its turn.
Its queue is read as for every waiting task: a prompt still in it holds the wait, and `prompt_pending` is true when the time runs out first.
While the task still works with such an open question (its agent works on in a turn the platform started), `task wait` waits as for every task and names the two fields once the task settled.
The hub bounds a
page of events in bytes as well as in count (03-api.md section 4.4); against an older hub, which bounds it by count
only, the tool asks for a page that is too large for its signed client again with half the count.

**Platform key (ADR-470, rule E-50).**
Every certified platform device opens the user's `CK` through the platform key
(04-crypto.md §4.15): a platform device that holds the user's `CK` seals it for the platform key by itself, so the
agent's credentials are usable on every platform device without a step per device - also in an organization that
admitted the user with `admit` (ADR-060's consent rule stays for devices of organizations).
Planned next step
(ADR-470 §6 b): the tool's upkeep seals the user's current `CK` for the newest usable epoch whenever no platform device
holds it yet (the user as wrapper; the certificate verified against the platform root of `state.json`).
Target of
ADR-538 (rule E-62): only the central executor of the platform opens the user's `CK`, runner devices of the platform
none (devices of an organization: ADR-538 §6, D-538-1); from step
P5 the seal of the planned next step goes to the central platform key (04-crypto.md §4.15), and the P6 release of the
tool rotates the user's `CK` once (ADR-538 §5); this paragraph describes the state built today.

The browser's background jobs (06-web.md §11 jobs 3-5) run around the commands (`agent_platform/upkeep.py`): before
every command that writes into an org or stores a credential, the owed pending rotations of every org of the user that
the user may send and the `CK` check; after it, catch-up wrapping of every org; `status` and every round of
`claude watch` run both.
A scope whose rotation is still owed is never sealed under (`rotation_pending`).
The result
names what was done under `upkeep` (only when something was done or failed), and a step that failed also stands in `refused` (`partly_refused`).
In the `CK` check an org whose log does
not verify entitles nobody; an org whose log the hub refuses makes the check wait (`reason: org_log_unavailable`); a
loss a rotation handled is kept in `state.json` (`handled_losses`) and not rotated for again, like the browser's
per-sign-in set; a further step re-signs a record of a replaced agent only under an epoch the user, the tool's agent
or an active agent of the user wrapped to the tool's agent, never under one only a former agent wrapped (ADR-082
§9.15, also after a later rotation of any client raised the bound above it); while a log
of the user's orgs does not verify, an epoch above that bound makes the rotation wait (`reason: cred_epoch_unjudged`).
A
retry of `pair --wait` that finds the pairing gone after a claim was sent is `pairing_failed` with
`reason: claim_lost` (another agent of the account revokes that one with `agents revoke --id`, or the user disconnects it in the settings).

Notification (hub, `agents/notify.py`): every account-changing action of an agent – passkey removed, recovery code
replaced, identity-bundle slot replaced, agent revoked, role or access changed or member removed, credential
written or deleted, admin or platform invitation created, device request sent – and every finished recovery creates
a notification `agent.account_change` (`org_id` null, `ref` = `<action>:<acting agent>:<target>`) for the user, and so
does the confirmation of a remote pairing by a browser session (`agent_paired_remote::<new agent>`, ADR-067) and a
further passkey added by a browser session (`passkey_added::<passkey>`, `04-crypto.md` §5.6) and an act an agent
proved with its own key (`agent_act:<acting agent>:<act>:<target>`, ADR-4880); the
list returns these rows only to clients that ask with `?account=1` (old web clients never see the new kind).
Account
audit: `GET /v1/me/audit` lists the user's account-level audit rows (agent pairing, claim, revocation, passkeys,
recovery) with `agent_id`; the settings show it as "Security activity".

The query language (ADR-906 §6, work package WM-10): `task search --org|--wg --query <text>|--filter <saved filter>
[--tz <zone>] [--state <task state>] [--group-by <hub field>]` parses the text (`agent_platform.taskquery`),
resolves every name through the sealed profiles of the organization and splits the query
(`agent_platform.queryplan`): the hub part goes to the hub as the filter `query` of the task list of each readable
workgroup (03-api.md §4.6), with `tz` – the time zone of the machine the tool runs on
(`agent_platform.querydays.machine_zone`: `TZ`, else where `/etc/localtime` points, else `/etc/timezone`, else UTC)
or `--tz`, each `UTC` or the name of a zone of a region of the zone database as the hub takes it (03-api.md
§4.6; another name of the machine's zone counts as UTC, another `--tz` is `tz_invalid`; a name the machine lists
and the hub does not - an old name such as `Asia/Calcutta`, which the zone list of the hub's image does not hold -
ends the search as `hub_refused` with the reason `tz_invalid`, whose next step is `--tz <zone>` with the current
name of the zone) –, and the client part is evaluated over the rows the hub answered, with the bounded scan of the lists and
the same zone.
The answer names the zone (`tz`), what went to the hub (`plan.hub`) and whether a part was evaluated
here; `count` is the hub's count (`source: hub`, with `--group-by` its `groups`) for a query without a client part
and otherwise the rows matched among those scanned (`source: scan`, `scanned`, `locked`, `complete`); while the hub
counts the tasks again (contracts/changes/KEPT-COUNTS.md: an empty or order-only query, also with `--state`), `count`
is `{"source": "hub", "counting": {"reason": "building"|"marked"}}` without `total`, the rows read stay the answer's
`tasks`, and no figure is made up (Review 2 of #2239 at 3168418, finding 3); `locked` is
the number of scanned rows the search passed over because a field the query reads is locked for the reader - rows
whose answer the readable fields do not fix, so each may belong to the result.
A text that is no query,
or one that cannot be resolved or split, ends as `invalid_argument` with `reason` `query_invalid`, `problem` (a code
of the parser, or of the resolver or the splitter - `not_evaluable` is the splitter's) and `position` or `field` - also for a text cut
off, for a character that is none of a query (white space other than space, tab, carriage return and line feed;
half of a surrogate pair; a mark or a digit of another script in a word), for a text nested deeper than the
language (`too_deep`: more than eight brackets, a function inside a function inside a function), and for a day or
an instant that is none of the calendar in the years 1900 to 2999.
The text is read in its normal form NFC; a
custom field is `cf["<name>"]` or, for a name of letters, digits, `_`, `.` and `-`, `cf[<name>]`.
A search whose statement the hub
stops after its time (`413 quota_exceeded`, scope `query`) ends as `hub_refused` with `query_too_expensive`.
The
tool takes now once per search for the part it evaluates; each request is answered at the hub's instant.
A
task row of the hub whose value is of another kind than its field ends the search as `hub_refused` with
`response_invalid`; a code the tool does not know (a hub newer than the tool) is a text and no such problem: in
the part the tool evaluates it passes no comparison of its field - also `!=` and `NOT IN`, which the newer hub
passes for the same task in a hub part -, counts as a value for `IS EMPTY` and is ordered last.
A sealed value is
read by the type of its field (`agent_platform.queryplan.usable`; ADR-906 §6): a text is a text of at least one
character, a set (labels, a multiple choice) a list of which the texts count, an integer an integer within
±(2^53 − 1), a date a calendar day, a boolean true or false.
One that is not of the type of its
field is no value, like a missing one: every comparison with it is false, also `!=`, `NOT IN` and `!~`,
`IS EMPTY` is true and `IS NOT EMPTY` false, and an order puts the task last.
What the reader cannot open is locked,
never empty (ADR-906 §6).
The labels and custom field values (`task.fields`, one full set that the newest event
replaces whole) are locked together when the newest one is under a key the reader does not hold or does not fit the
contract.
The ticket (`task.meta`) is built field by field, so title, description, repository and GitHub
organization are locked each on its own: when an event the reader cannot open is newer than the newest readable
event that carries a text for the field (`agent_platform.tasksearch.ticket_fields`).
A locked field passes no
clause, not even `IS EMPTY`, and is ordered last with the tasks without a value; `NOT` is the plain negation also
over a locked field (`NOT title IS EMPTY` selects a task whose title is locked).
Of `text` with one of title and
description locked only what is certain passes: `~`, `=`, `IN` when the readable part matches, and `IS NOT EMPTY`.
A row of the answer carries `meta_locked` (a field of the ticket is locked: a null `title` is then unknown or
missing) and `fields_locked`.
Saved filters are
`task filter save|list|rename|share|delete` (`agent_platform.tasksearch`): sealed `filter.profile` events of the
organization, owned by their author, private or shared, removed from the lists by a mark in a newer version; a
name names the user's own filter before a shared one of another member, and a name of several shared ones only
is `filter_ambiguous` with their IDs (`filters`); a text of the form of an ID (a UUID, in either case) is looked up
as an ID only, never as a name - an ID that is no listed filter is `filter_unknown`, also when a filter carries
that text as its name; the name of a filter is compared like the names inside a query -
trimmed, lower case, in the normal form NFC (`agent_platform.queryplan.folded`) -, where it is looked up and where
a name of the user's own filters must be free (`filter_name_taken`).
`--group-by` takes a hub field under its name or an alias.
The
session tool that lists tasks takes no query: nothing is parsed on a device.

A command of work management (ADR-906) asks the hub for its switch once per run, before its first request to a route
of that feature (`agent_platform.work`: `command` wraps the command's work, `require` is the question): it reads
`features.work_management` of `GET /v1/config` (03-api.md §4.1) with its signed request – the hub signs the answer;
inside a platform session the relay forwards it like every `GET` – exactly where the web client reads the switch.
While the hub says off, or names no `features` (a hub from before the switch), the command ends as `hub_refused` with
`reason` `work_management_off`, whose next step says that work management is switched off on this hub, and no request
reaches a route of the feature.
While the hub says on, every answer means what it says: a `404 not_found` is an object
that does not exist or that the user cannot read.
The tool holds no switch of its own.

Milestones (ADR-1049 §11, `agent_platform.milestones`, the twin of the web pages `/o/:org/milestones…`):
`milestone create --org|--wg --title --goal --target <YYYY-MM-DD> [--time <HH:MM>] [--tz <zone>] --responsible
<user_id>|me`, `milestone list [--org] [--wg] [--state open|ended] [--task]`, `milestone show --milestone`, `milestone
edit --milestone [--title] [--goal] [--target] [--time|--no-time] [--tz] [--responsible]`, `milestone close
--milestone` (cancels), `milestone link-pr <owner>/<name>#<n> --milestone [--wg]`, `milestone unlink-pr
<owner>/<name>#<n> --milestone`, `milestone link-task|unlink-task --milestone --task`, `milestone item add --milestone
--text`, `milestone item done --milestone --item [--undo]` and `milestone item remove --milestone --item`; `--org` may
be left out when the user is a member of one organization only (`org_ambiguous` otherwise).
Every command asks the
hub's switch first, `features.milestones` of `GET /v1/config`, and ends as `hub_refused` with `reason`
`milestones_off` before any other request while it is not true.
The title and goal (`milestone.profile`) and the texts
of checklist items (`milestone.item`) are sealed and opened with the user's keys; the pull requests of a milestone are
opened from their link rows with `pulls.open_row`.
`link-pr` finds the link row with `pulls.lookup` in the milestone's
workgroup (of a milestone of the organization in every workgroup of it the user reads, `--wg` chooses one): none is
`pr_not_linked`, links in several workgroups are `invalid_argument` with `reason` `ambiguous` and `wgs`, a pull request
the milestone holds under another link row is `invalid_argument` with `reason` `pr_in_milestone`.
The hub's refusals
`409 conflict` `milestone_ended` and `400 request_invalid` at a milestone field become `hub_refused` with `reason`
`milestone_ended` and `milestone_field` (with `field`).
The state, its reasons and the figures are the hub's; the tool
computes none.

The commands of the watchers (ADR-906 §9, work package WM-16a, `agent_platform.watchers`; 03-api.md §4.6 and
§4.9): `task watch` and `task unwatch` (the user watches a task or
stops), `task watchers` (the watchers page by page with the hub's total; `--add USER` adds another person),
`task mention` (names to the hub whom a text of the task mentions: `--text` sends the text as a prompt first, `--event`
names a prompt or whiteboard entry the user wrote before) and `notifications settings` (the user's switch per
notification kind of work management, `--set KEY=on|off`, sent with `PUT /v1/me/settings` beside the other settings as
they are stored).
The hub's refusals keep their code; three get a reason with a next step: `watcher_limit` (a task's
200 open watches), `watcher_not_reader` (the person does not read the task) and `mention_event` (the event is no text
of the task written by the user).
In `task search` the list function `watchedBy(<person>)` - a person by name or
ID, or `currentUser()` - selects after `IN` and `NOT IN` of `task` the tasks a person watches; the hub evaluates it,
so a client part that holds it is `not_evaluable` (03-api.md §4.6).

Codes (closed list in `agent_platform/errors.py`): `not_paired`, `agent_revoked`, `hub_unreachable`, `hub_timeout`, `hub_refused`,
`pairing_timeout`, `pairing_failed`, `claude_login_missing`, `claude_login_expired`, `claude_cli_missing`,
`setup_token_failed`, `no_org`, `no_device`, `not_admin`, `partly_refused`, `not_done`, `invalid_argument`, `state_damaged`, `internal`, `no_write_access`, `not_inviter`,
`device_request_failed`, `hub_too_old`, `pairing_pending`, `no_pending_pairing`, `pairing_busy`, `already_paired` (ADR-082 §9.14), `last_admin`, `not_found`, `credentials_blocked`,
`rotation_pending`, `community_key_missing`, `not_own_account` (KOR-62), `mac_unsupported`, `release_unavailable`,
`admin_cancelled`, `install_failed`, `device_installed`, `not_installed` (KOR-59), `github_login_missing` (KOR-65),
`pr_not_linked`, `pr_no_conflict` (KOR-48), `pr_state_unavailable` (ADR-1316 P2), `not_in_session` (KOR-57), `not_orchestrator`, `orchestrator_starting`, `prompt_taken` (ADR-706,
`telegram-prompt --session`), `bot_in_use` (ADR-706, `telegram connect` and `telegram unlink`), `claude_account_unreadable`,
`subscription_duplicate_account` (HOT-39), `ssh_missing`, `terminal_refused` (ADR-544),
`kas_refused`, `kas_incomplete` (`subscriptions mailbox --from-kas`), `github_app_refused` (ADR-681, `github connect
--app-id`), `telegram_refused`, `telegram_unreachable` (ADR-904 S2b, `vault telegram`), `sign_in_failed` (ADR-904 S2c,
`mailbox signin`), `vm_size_invalid` (ADR-1085, org create, wg create and wg placement with --session-vm-cpus: a
size that is not on offer, with the fixed sentence of the package catalogue and the reason), `deploy_refused`,
`signing_failed` (ADR-849 §7, `deploy sign`), `browser_failed` (ADR-5285, `browser open` and the commands that operate a browser), `constraints_unpublished` (ADR-1316 D-7, a save of the workgroup settings
whose merge constraints are not published, and `wg settings publish`).
Every fixed text that names a step with a person has a row in the table "Without a person" of
`docs/platform/agent-parity.md` with the way without one (`tests/platform/test_without_person.py`).

### 8.5 Reading the local Claude Code login
Read-only, never a login, logout or refresh, never a write to the profile or the keychain. macOS: the generic password
`Claude Code-credentials` of the login keychain through `/usr/bin/security find-generic-password -s … -w` (Claude Code
stores it with the `security` tool, so reading normally needs no confirmation; if macOS asks, the user allows it),
then `$CLAUDE_CONFIG_DIR/.credentials.json` / `~/.claude/.credentials.json`.
Linux: the credentials file.
The JSON
`claudeAiOauth` yields `accessToken` and `expiresAt` only; the parsed refresh token is dropped at once and never
stored, sent, logged or printed; a parse failure reports `claude_login_missing` without content.
An expired token is
`claude_login_expired` (next step: use Claude Code once, or `claude setup-token`).
The login token carries the scopes
of the Claude Code login (broader than the inference-only scope of a setup token); the guide recommends the setup
token as the lasting way.

`agent-platform credentials set-subscription --family openai` names the account the same way (ADR-1882 as amended on 2026-12-27): the hex SHA-256 of `openai-account:`, the account ID, `:` and the lower-case address, both read from the login itself.
Towards a hub that does not take it yet the tool stores the login without it.

Before the token is stored (HOT-39, ADR-081 §8) the tool reads the provider's profile endpoint with it (`GET
https://api.anthropic.com/api/oauth/profile`, `AGENT_PLATFORM_ANTHROPIC_PROFILE_URL` overrides it; the headers of the
usage endpoint) and sends the account as `account_ref` (hex SHA-256 of `claude-account:` and the lower-case account
UUID, never the address) beside the sealed record.
`401`/`403` stores the token without it, but into no further record by the address of the local login (`own_unproven`, §8.4); any other failure is
`claude_account_unreadable` and nothing is stored.
A setup token has no profile scope and the usage endpoint refuses it
too, so its account is never named: a setup-token copy of an organization's account (`claude setup-token`, or a device
`claude.login` without `subscription_id`) is neither refused nor recognised - an accepted residual risk (ADR-081 §8).
`409 subscription_duplicate_account` (the account is already a
subscription of one of the user's organizations) ends as `subscription_duplicate_account`, nothing is stored; `claude
watch` reports it once on stderr and then sends neither that token nor that account again until Claude Code is signed
in with another one; `claude service install` syncs once first and installs nothing for such an account.

## 9. Threats

- Attacker: Third party sends a pairing link (or an invitation link with a pairing) with its own agent
  - Protection: loopback handover: `r` reaches only a listener on the confirming computer, and without `r` the agent can neither claim nor open the identity; unclaimed pairings expire in 10 min; the page warns to confirm only a connection the user just asked for (name and computer on the page come from the link and prove nothing)
  - Residual risk: another local OS user of a shared computer listening on the loopback port; a careless user on a computer where the attacker already runs code
- Attacker: Malicious hub or database writer
  - Protection: fragment fingerprint against key swaps; `r` never reaches the hub, so it cannot open `bundle_ct` even with its own key in a phishing link and cannot give the agent a forged identity; the tool verifies logs, wraps and the platform log itself (§8.3)
  - Residual risk: hub serves malicious JavaScript (as `04-crypto.md` §9); withholding data; forged agent rows in the list (labels are not signed)
- Attacker: Agent (stolen, prompt-injected or careless) pairs an agent of its own
  - Protection, since ADR-5003: an agent with full access confirms a pairing with its own key, the certificate names it (`via`), the person is told at once, and the new agent - a standby agent behind a recovery code too - ends with it.
    Several orchestrators at once are allowed (ADR-432); each has its own keys and certificate and is listed with kind, place and last use, with "Disconnect" per entry
  - Residual risk: on an account without a passkey an agent can replace the recovery code (`PUT /v1/me/bundles/recovery`, signed request, no assertion) and run the anonymous recovery with a software authenticator, which adds a passkey that outlives the agent.
    On an account with a passkey it makes no code, and every passkey and agent it adds ends with it (ADR-5003 sections 4 and 8).
    Countered only by visibility: notifications `recovery_replaced` and `recovery_finished` (passkey added), the passkey list, the agent list, the account audit, "Disconnect all agents" and `runbooks/agent-account-takeover.md`.
    Since ADR-432 such an agent can no longer *replace* (revoke) the person's other orchestrators by pairing; a user who confirms a foreign pairing adds it next to their own (the warning of §5.1 step 2)
- Attacker: Replayed confirmation or claim
  - Protection: pairing single-use; confirmation only from the pairing-tagged session within 300 s; claim bound to the agent key and to `claim_hash`; signed-request nonce store
  - Residual risk: –
- Attacker: Prompt-injected or careless agent
  - Protection: none that limits it (owner's decision, §6); full audit "by agent", notifications of account-changing actions, visible list, one-click "Disconnect all agents"
  - Residual risk: everything the user can do
- Attacker: Stolen agent key and state
  - Protection: explicit revocation at once of exactly that agent ("Disconnect" in the list, `agents revoke`; since ADR-432 a new pairing no longer revokes it by itself); notifications `agent.account_change` (passkey removed, recovery code replaced, agent revoked) and of every finished recovery (passkey added); last use in the list; keychain where available
  - Residual risk: a full account takeover until revoked, lasting beyond it: passkey removal, recovery-code replacement, an own passkey added through recovery and with it new pairings (row above); what was read stays read.
    An agent may revoke the other agents of its user (`agents revoke`, `DELETE /v1/me/agents/{id}`, ADR-432 §4), so a stolen agent key can also disconnect the person's other orchestrators; the person sees it in the agent list and the notification `agent.account_change` and pairs again.
    After a takeover: disconnect all agents, remove unknown passkeys, replace the recovery code, then pair a fresh orchestrator (runbook)
- Attacker: Revoked agent
  - Protection: the first line: the resolver refuses its key at once (`key_revoked`), so the hub accepts no request and no log entry of it; sealed identity deleted at the hub; open live streams and open screens (ADR-106 §3b) closed; the tool deletes its state;
    it is removed from every log with the rotation of everything it read and the user's `CK` is rotated, so it can sign nothing valid any more (its author signatures fail `revoked_agents` in every verifier); the user's other agents are untouched and receive the new epochs.
    Every log verifier (hub, runner, web) also guarantees, independent of the hub (ADR-432): a certificate issued since ADR-432 (`v: 2`) is valid only in an entry that adds its agent `alongside`, so no agent paired since then can replace other agents in any log;
    an agent adds itself to a log only above the generation of every agent of its user there (an older agent is added by its user's client, which leaves out the agents the logs or the hub revoke), so an agent removed in one log cannot add itself to another log of its user that already holds a newer agent
  - Residual risk: the agent held the user's identity (paired before ADR-082): what it read stays with it, and its copy of the identity would open later wraps of a future database leak; identities do not rotate in this version (roadmap); a passkey it added through recovery stays until the user removes it
- Attacker: Records of an explicitly revoked agent (ADR-432)
  - Protection: readers accept as author only the user, an active and not revoked agent of the user, an entitled device or - for a company record - an active admin or its active, not revoked agent;
    a record whose author was revoked is `unverifiable` and never used: a GitHub operation that needs it fails at once with the reason and the one step that repairs it (connect the account again), never stays pending, and a commit is never pushed unsigned when the account has a signing key; the web and the tool show the record with reason and step
  - Residual risk: until an admin connects the account again the organization works without it; adding a further orchestrator never causes this (it revokes nobody)
- Attacker: Many active orchestrators (ADR-432)
  - Protection: every one is a full delegation of its person (as one was); each has its own keys, certificate and approval: a pairing still needs the person (the passkey gesture, or for the hosted orchestrator the person's browser session, §11a; to be opened, ADR-4749 A1 and A3); the list shows all of them; revocation is per agent and leaves the others untouched
  - Residual risk: there is no upper limit on the number of orchestrators (owner's order); the surface grows with the number of agents a person keeps, and the person decides how many
- Attacker: An orchestrator of the person closes the task of the hosted orchestrator (ADR-320, ADR-432, ADR-763)
  - Protection: closing a task is a write every agent of the person may make (ADR-056 §4, ADR-1528); the end of the session revokes that hosted orchestrator's agent (`session_ended`, §11.5), and the audit names the agent that acted
  - Residual risk: one orchestrator of a person can end the session of the hosted one this way; the person sees it in the task list and the agent list, and the next opening of `/orchestrator` reopens the same task (ADR-763 §5)
- Attacker: Compromised computer of the agent
  - Protection: private key `0600`; revocation in the settings
  - Residual risk: equals an unlocked browser of the user: identity and the user's readable data
- Attacker: Claude login token leak
  - Protection: read-only, never logged; encrypted under `CK` before it leaves the computer
  - Residual risk: the token is valid until it expires (hours) and has the scopes of the Claude Code login
- Attacker: Third party sends the user a **remote** link of its own agent (with its code), ADR-067
  - Protection: explicit mode, the warning of §5.4, the typed agent code, 300 s deadline, the return code the user must hand to *that* agent, notification on every client, banner while a remote orchestrator is active, the list with its computer name, one-click "Disconnect"
  - Residual risk: **higher than loopback:** a user persuaded to open the third party's link, type its code and send the return code back confirms the third party's agent – a full account access until revoked (device-code phishing class); accepted by rule E-04 and reading A3 of `KONZEPT.md`
- Attacker: Same through an invitation link (new account)
  - Protection: as above; the code is asked before the passkey is created
  - Residual risk: no other client receives the notification then; the banner appears at the next sign-in
- Attacker: Malicious hub forges the remote handover (own `r'`, own identity)
  - Protection: return code derived from the browser's `r`, checked by the tool before anything is claimed or stored
  - Residual risk: 40 bits, one attempt
- Attacker: Malicious hub swaps the agent key or flips the mode
  - Protection: fingerprint from the link; the page compares `m` with `remote`; the hub requires/refuses `handover_ct` by mode
  - Residual risk: as above (malicious JavaScript of the hub)
- Attacker: Phished agent hides the notification (marks it read)
  - Protection: banner from the agent row, not from a read state; audit
  - Residual risk: the agent can disconnect itself and the banner goes away – then it has no access any more
- Attacker: Attacker grinds a pairing with the same agent code
  - Protection: the hub's nonce in the code input: one hub registration per attempt, rate-limited (§2)
  - Residual risk: –
- Attacker: Someone reads the link, the agent code or `handover_ct`
  - Protection: none is a secret; `handover_ct` sealed to the agent's key, single use, cleared at claim, revocation and deadline
  - Residual risk: –
- Attacker: Someone reads the return code
  - Protection: useful only to the holder of the agent's private key, within the claim deadline
  - Residual risk: –
- Attacker: Someone registers an account of an agent alone (KOR-62, ADR-071)
  - Protection: only with an invitation: `inv_sig` of `sk_inv` over the account text; the invitation is bound once; the limits of a registration apply
  - Residual risk: the holder of an invitation code gets an account – exactly as with a passkey registration (the code is the authorisation, rule E-27)
- Attacker: Hub or database writer swaps keys of an agent account
  - Protection: the hub never sees the identity's private key; `id_sig` and `agent_sig` bind identity, agent and invitation, and the tool keeps its own state (§8.3)
  - Residual risk: as for every account: malicious hub withholding data; a hub can register an account of its own choosing only with an invitation code it never sees
- Attacker: Stolen recovery code of an account without a passkey
  - Protection: `recovery/begin` limits (5 per hour per source, 20 per day per code); the move revokes the current agent (its next request: `key_revoked`), the user is notified (`recovery_finished`), audit `agent.register`
  - Residual risk: full takeover of that account, as a stolen recovery code of a person (§9 row "stolen agent key"); keep the code like a private key
- Attacker: Stolen agent key of an account without a passkey
  - Protection: revocation by a recovery with the code (the stolen key is revoked); `agents list`, audit
  - Residual risk: the thief can confirm further orchestrators itself (`agents confirm`, ADR-432: next to the others, none is replaced) and replace the recovery code (`recovery new`); the holder of the code can take it back only until the thief replaced the code.
    In such an account several agents may hold the account's identity (the registering agent holds it by design, ADR-082 §7); revoking one of them ends its access at the hub but does not take back its copy of the identity: the remedy is the recovery with the code, which moves the account to the recovering agent and revokes the others, and a rotation of the identity once it exists (roadmap).
    Same class as the row "stolen agent key" for persons, without a person to notice
- Attacker: Agent of a person's account tries the passkey-free paths
  - Protection, since ADR-5003: `POST /v1/me/agents` takes only an agent with full access that signs with its own key, and what it confirmed ends with it; `recovery/finish` with `agent` takes only the identity's proof, which the recovery code opens; the last passkey of an account cannot be removed (`last_passkey`), so an agent cannot turn a person's account into one without a passkey
  - Residual risk: –

## 10. Tests
The end-to-end scenarios of the agent access are E2E-49 and E2E-50 (`07-testing.md` §2.1; E2E-40 and E2E-41 there
are other scenarios).
Everything else below is part of this package.

Hub: resolver, route parity (every registered user route admits an active agent, the refused routes exactly `EXCEPTIONS` of §6 until they are opened), the same effect as the person for every writing route (ADR-4749 section 3), an agent cannot confirm a pairing (until A1 is opened), a second pairing leaves the first
active (two `confirmed`/`active` rows, also under concurrent confirmations; an agent entry without `alongside`
refused with `client_outdated`, an `alongside` batch refused with `peer_outdated` while a device lacks
`log.agents_alongside`, ADR-432), notifications of account-changing agent actions, per-source limit, pairing life cycle, gesture
binding, claim with and without the right secret, revocation, audit `agent_id` and hash compatibility, orphan
deletion and export with agent rows, migration on the previous schema with data.
Web: fragment parsing, fingerprint,
seal/open against the vectors, `/connect` screen (mismatch, expired, gesture retry, same-tab handover), invitation
with pairing (platform and org invitation, broken link, expired request, expiry before the sign-in, `/connect` resumed
from the route state), settings list (every orchestrator and the history) and disconnect per entry, audit marker,
`login_token` records in the settings and the CK re-wrap job.
Agent tool: every command against a real hub (test
PostgreSQL) and the doubles, the listener (host header, foreign pairing, bad `r`, bind address), token readers
against fake `security` programs and credential files, secret canaries on every output and error path, every command
of §8.4 against the hub fake with the web client's checks and crypto (also the work VM panel, the invitees and the
inherited access of admins), and the parity test of §8.4 (web source, hub routes, parser and guide).
E2E-49
(the loopback pairing of an existing account, then the agent alone, without a browser, runs a whole user journey:
team organization, invitation, workgroup with a grant, platform device, task with prompt followed to the result,
further prompt, interrupt, stop and close, whiteboard entry, member removal with key rotation, its attempt to confirm
a pairing refused, revoking itself), E2E-50 (the pairing from another computer below, a second pairing next to the
first); the new account through the invitation with pairing is covered by the web client tests; attack tests: a
link opened on another computer (no listener), a reused pairing, a revoked agent, a foreign account's pairing, a
hub-substituted bundle, an agent that tries to confirm a pairing (`403 forbidden`).

Remote pairing (ADR-067, KOR-42): vectors of §3 (agent code, handover, return code, typed forms) in all three
implementations; hub: creation and lookup with nonce and 300 s, `handover_required`/`handover_unexpected`, the 600 s
claim deadline, `GET /v1/agent/handover` only for confirmed remote rows, `handover_ct` cleared at claim, revocation
and deadline, notification and audit details, `remote` in the list, loopback answers unchanged, migration 0017 on the
previous schema with data; web: link parsing with `m=remote`, mode mismatch both ways, code input (normalisation,
wrong code keeps the button disabled), return code, waiting state, banner, invitation asks the code before the
passkey; tool: `pair --remote`, every outcome of `--wait`, `hub_too_old`, pending state removed in every terminal
case, `register --remote`, secret canaries, an end-to-end run against the hub fake whose "browser" seals the
handover; E2E-50 against the real hub and web client.

Account of an agent alone (KOR-62, ADR-071): vectors of §3 (account and recover texts, their signatures, unknown
methods) in all three implementations; hub: `POST /v1/agent-accounts` with a platform and an org invitation, every
refusal, the identical repeat, the orphan job, `recovery/finish` with `agent` (replacement, beside the passkeys of a person
with the ceremony kept, wrong signatures, rollback on a taken key), `POST /v1/me/agents` by the agent of an account
without and with a passkey; tool: `register --own-account`, `recover`, `agents confirm` against the real hub (the whole
journey: register, private org, team org, a second agent through an org invitation, a person joining, the move, the
hand-over) and their refusals; the table "Without a person" (`test_without_person.py`); E2E-54 ("agent alone": no
browser step, no passkey, plus the person's web view of the agent's membership and vice versa).

## 11. Orchestrator on platform hardware (KOR-57 stage b, ADR-082 §6 and §9.6-§9.9)

Concept idea 34: an orchestrator may run on DFX hardware.
A running **main session** of the user's own task in
the user's **private organization** on a **platform device** becomes one of the user's orchestrators.
Same rights
(§6), same revocation (§5.3), same audit (§7), same rule as every pairing (ADR-432: a session pairing is added next
to the person's local orchestrators and other platform orchestrators and replaces none of them).
Hub:
`agents/orchestrator.py`; web: `core/agents/orchestrator.ts`, `ui/screens/session/OrchestratorAction.tsx` and
`OrchestratorDialog.tsx`; runner, guest and tool: 05-runner.md and §8.

**Which session.**
Main session (depth 0), task owner = the user, organization private, created by the user and with
no other active user member (so the session's events are readable only by the user, the user's agent and the executing
devices, ADR-082 §9.6), an active platform device, state `working` or `idle` (the VM runs and can draw keys).
The hub
refuses everything else with `409 orchestrator_unavailable` (`detail.reason` `not_main`, `analysis` – a session of an
analysis task, which only reads, ADR-097 §2 –, `not_private`, `not_platform`, `not_running`; registering keys also
`not_requested`); the session page offers the step only to the
task owner of a running main session for which `GET /v1/sessions/{id}/orchestrator` says `available`.

1. **Request.**
   The page's dialog sends `POST /v1/sessions/{id}/orchestrator` (only the browser session of the task
   owner: an agent – also the user's own – or a device gets `403 forbidden`; a session cannot ask for itself, it has
   no browser session).
   The hub records `orchestrator_at` and hints the device (`session.orchestrator`); a runner that
   missed the hint finds the work in `GET /v1/device/state` (`orchestrators`, step `keys`).
2. **Keys in the VM.**
   The runner has the guest draw the key pair inside the VM (the private part never leaves it) and
   registers it with `POST /v1/device/orchestrator-pairings`, signed by the device, together with
   `device_sig = Ed25519_device(P‖"orchestrator-key\0"‖canonical({"fp","pairing_id","session"}))` over the
   fingerprint `fp` (§3).
   The hub checks the proof of possession, `fp` and `device_sig` under the device's registered
   key and binds the open pairing to the session, its device (`device_id`) and – through the session – its task owner.
   Keys are registered only for a request the session has not answered yet (requested after the newest pairing of
   the session, else `not_requested`: a new orchestrator needs a new gesture, ADR-082 §9.9).
   The same keys again after
   their pairing expired unconfirmed open it anew (new `created_at` and `expires_at`); a confirmed pairing holds the
   session only until its claim deadline, and keys of a confirmed, revoked or claimed pairing are `409 id_conflict`.
3. **Approval.**
   The dialog reads the pairing (`GET /v1/sessions/{id}/orchestrator`, every second, at most 60 s),
   checks in the verified log that the organization is the user's private one (private, founded with the user's
   key, no other active user member; else `orchestrator_unavailable`), that the keys have the fingerprint `fp` and
   that `device_sig` verifies under the device's key from the
   **verified platform log** (a `device_certify` not ended), else `pairing_mismatch`.
   It shows the session ("This
   session"), its device by name, the full-access text, that the user's other orchestrators keep working (ADR-432) and
   that the key stays inside the session on DFX hardware and ends with it.
   "Confirm with passkey" runs the login
   ceremony tagged with the pairing and confirms with `POST /v1/me/agents` exactly as §5.1 and §5.6 (certificate, one
   batch per organization with `agent_add{alongside: true}`, `cred_wraps`); the hub accepts the confirmation of a session pairing only from
   the task owner's browser session (an agent, also the one of an account without a passkey, `403 forbidden`) while
   the session is still allowed.
   The label the browser seals for itself names "A session on DFX hardware" and the
   device (never an ID, ADR-073).
4. **Signed handover.**
   The browser seals `{k, r}` to the session's key in the remote format of §3
   (`P‖"agent-handover\0"‖canonical({"agent","user"})`) and signs the ciphertext with the user's identity:
   `sig = Ed25519_user(P‖"orchestrator-handover\0"‖canonical({"ct","pairing","session"}))`
   (`POST /v1/agent-pairings/{id}/orchestrator-handover`; the hub checks `sig` too).
   The device is hinted
   (`orchestrators` step `handover`), fetches `{ct, sig}` and the task owner's ID from
   `GET /v1/device/sessions/{id}/orchestrator`, checks `sig` under the owner's key from its verified log and passes
   `ct` with the owner's public keys into the VM unopened.
   A hub cannot hand the session an account of its choosing.
   The tool in the VM claims within 120 s as a remote agent does; the dialog reads the agent list until the row is
   active (connected) or gone (failed).
5. **End.**
   Every transition of the session into `stopped`, `failed` (any reason: VM reset, device unassignment, …)
   or `suspended` (a suspended VM holds no keys) revokes its confirmed or active orchestrator in the same transaction
   (`revoked_reason` `session_ended`, its open streams closed after the commit) and deletes an open pairing of it.
   Exceptions for the hosted orchestrator: its suspend keeps it (ADR-320 §4).
   Since the owner's decision of 2026-12-22 ([ADR-940 §7](../adr/940-monitor-mode.md) amendment), a `stopped` or
   `failed` of its main session that is neither a person's stop nor the end of a closed task parks it (active, claim
   `missing`).
   The next main session of the same task and owner on the same device takes it over without a new approval
   (`agent.takeover`).
   A parked one that is not taken over within 30 days (`TAKEOVER_BOUND_SECONDS`) is revoked, and so is one the owner
   paired anew, and one whose task is closed or whose later main session a person stops, on any device.
   Every placement of the next main session prefers the device that keeps the state; a session on another device
   leaves the orchestrator parked there.
   The
   same revocation follows, in the transaction of the change, when the session stops fitting while it runs: another
   user becomes a member of the private organization (an org log append) or the device is decertified (a
   platform-log append); the log removal follows by the user's clients
   (§5.6).
   The agent list shows such an agent "On DFX hardware, in a session of one of your tasks" (`session_id`).

- Threat: Hub or runner substitutes the session's key
  - Protection: `device_sig` over `fp`, checked by the browser under the device key of the verified platform log; the dialog names device and session; the hub binds the pairing to that session and device
  - Residual risk: a compromised device: equals a compromised computer of a local agent
- Threat: Hub hands the session an account of its choosing
  - Protection: the handover is signed by the task owner and checked by the runner under the owner's key from its verified log
  - Residual risk: KOR-55 not built: the runner trusts the hub's binding of session and task owner
- Threat: Runner reads the VM at run time
  - Protection: –
  - Residual risk: accepted: the device the user assigned already sees the session's plaintext
- Threat: A session (or the user's agent) makes itself the orchestrator
  - Protection: request, confirmation and handover only from the task owner's browser session; the confirmation needs the pairing-tagged passkey login
  - Residual risk: –
- Threat: A session outside the private organization or on an org device
  - Protection: refused by the hub and not offered by the page
  - Residual risk: –
- Threat: Handover withheld or replayed
  - Protection: pairing single-use, claim deadline 120 s, claim bound to the agent key
  - Residual risk: denial only

## 11a. The hosted orchestrator (ADR-320, ADR-763)

A user has exactly one hosted orchestrator, always the same one (ADR-763, the owner's decision of 2026-12-07), next to
any number of other orchestrators of the user (local agents, a main orchestrator made by hand; ADR-432).
The menu entry
**Orchestrator** (every signed-in user; desktop navigation below Home and Tasks, the phone's bottom bar) opens
`/orchestrator`, which finds or creates that one in the background and opens it (`core/agents/hosted.ts`); there is no
list and no way to create a second one.
The page shows the orchestrator's state as the hub computes it (ADR-320 §1a:
"Orchestrator wird gestartet …" only while it starts).

1. `GET /v1/me/orchestrator` (`user`, read audit `read.me.orchestrator`): `{orchestrator, orchestrators}`.
   `orchestrator` is the user's hosted orchestrator, also when its task is closed, or null while the user has none:
   `{task_id, number, org_id, wg_id, task_state, created_at, session: {session_id, state, device_id} | null, agent:
   {agent_id, state, last_used_at} | null, status}` – the newest main session of the task, that session's newest
   orchestrator agent (`state` as the agent list shows it) and the computed `status` (`phase`
   `closed|ended|stopping|waiting|starting|paused|connecting|running`, the `step` of a start, `since`, `reason`,
   `until` of a quota pause, `resumable`, `prompt_waiting`; `agent_hub.agents.hosted.status`).
   `orchestrators` holds the
   same entry while its task is not closed, else nothing (the web client of ADR-432 §7 during a rollout); `number` is
   1 for one created since ADR-763 (an older one keeps its number).
   `hub.hosted_orchestrator_task` holds at most one
   per user (unique index, migration `0097_hosted_orchestrator_one_per_user`); a user with a second one that only
   `hub.hosted_orchestrator` names (a row of a rollout) keeps both, and the hub names the newest whose task is not
   closed, else the newest (ADR-763 §4).
2. **Creation** (only without one): `POST /v1/tasks` in the default workgroup of the user's private organization (the
   verified log, `privateOf`) with a fixed first prompt, the sealed title "Orchestrator" and `orchestrator: true`.
   The
   hub stores the row of `hub.hosted_orchestrator_task` (and names it in `hub.hosted_orchestrator` for the previous hub
   code) and the task's snapshot of the built-in profile `orchestrator` in the creating transaction, audit
   `task.create` with `orchestrator: true`.
   Under the user's lock it refuses a second one: `409
   orchestrator_unavailable` (`exists`) while the user has a hosted orchestrator, whatever the state of its task, also
   for concurrent requests; the unique index on `user_id` refuses a second row in the database as well, with the same
   answer; the page then reads the one again and goes on with it.
   `409 orchestrator_unavailable`
   (`not_private`) outside the user's private organization, `400 request_invalid` (`/orchestrator`) for a captured task
   or an analysis.
3. The page follows the orchestrator's status until it is `running` or `connecting`: a `resumable` one gets one prompt
   (the first prompt again when `ended` or `closed` - the prompt reopens a closed task -, a resume prompt when
   `paused`; never while `prompt_waiting`); a pause that cannot go on now, one still paused a minute after that prompt
   and any state that lasts longer than a start are shown with their reason, since when and until when, followed live,
   and "Jetzt fortsetzen" stands where a resume is possible.
   While the status is `connecting` with the reason
   `claim_missing` (the agent is active and the session's device measured its claim missing in the session's VM after
   a move to another VM; the hub orders the restore, ADR-320 §4) the page **starts no pairing**: it follows the status
   until it is `running`, `connecting` without that reason (the hub revoked the agent - its claim was lost, or the
   restore passed the hub's bound, reason `claim_lost` - and step 4 runs as usual), another phase, or a start's time passed (shown as held,
   followed live).
4. Unless the session's agent is active, the steps of §11 run without the dialog: request, keys, the browser's checks
   (private organization, `fp`, `device_sig` under the device key of the verified platform log), the confirmation and
   the signed handover.
   **No pairing-tagged login**: the hub accepts the confirmation of a pairing of the main session
   of the user's own hosted orchestrator from the user's browser session (owner's decision, ADR-320 §2); every
   other check of §11 stays.
   An expired sign-in is the normal sign-in (the route needs the unlocked identity).
   **One
   start at a time** across the tabs of the browser: the start holds a Web Lock of the user (`navigator.locks`); a tab
   that opens the page while another one starts waits for it and then starts itself, which finds the orchestrator
   running and opens it - one pairing, never two (a browser without Web Locks starts in each tab on its own; the hub
   still takes a confirmation or handover of the same pairing again only with the same values).
5. The page opens the task (`/o/{org}/t/{task}`, the Claude Code view).
6. **Closing** its task (the task page, or another orchestrator of the person: `POST /v1/tasks/{task}/close`) ends its
   session and revokes its agent (`session_ended`, §11.5); the orchestrator stays the same one: its row and its fixed
   profile stay, and the next opening of `/orchestrator` reopens the task with the first prompt (ADR-763 §5).

The task's profile `orchestrator` is never changed or cleared (`PUT /v1/tasks/{task}/agent-profile` → `403
forbidden`, reason `orchestrator`), and no other task gets it by a change (the same refusal); the task's own snapshot
decides, not the user's row of `hub.hosted_orchestrator`.
The orchestrator acts for its user with its user's rights through its agent tool ([ADR-1528](../adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md), [E-91](../KONZEPT.md#e-91), [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md)): the hub admits its agent on every route its user's locally connected agents are admitted to.
The one exception is `agents.scope.ORCHESTRATOR_EXCEPTIONS`, the steps of the account's security that wait for the person's confirmation until their group of ADR-4749 opens them.
Its agent tool runs every command of its user but the commands of that gap and those that act on the computer the tool runs on (`agent_platform.relay.SESSION_REFUSED`, `LOCAL_OPTIONS`), which ADR-1750 section 2 leaves out of scope.
An option that reads or writes a file takes only a file the MCP call carries (`files`) or returns (`outputs`), never a path, because the tool reads the agent's keys (ADR-1750 gap G2).
The merge requests, grants, managers and the freeze it has like its user; the hub refuses them only to an agent acting as a session (ADR-1660, ADR-1433).
It has the same mission as its user's local orchestrator ([ADR-2807](../adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md)); [orchestrator-mission.md](../orchestrator-mission.md) names per duty the rights and tools, and `tests/platform/hub/agents/test_orchestrator_mission.py` holds it.
Its own sandbox stays limited by its profile: it looks up code and web pages read only (ADR-912), with the GitHub reads, `github.checkout`, `browser.open` and `browser.close`, without the right `browser.input`.
It coordinates pull requests and issues with `github.comment`, `github.create_issue`, `github.update_issue` and `github.update_pull_request` (ADR-2807 section 2), and with the notes `pull.note` and `pull.note_list` (ADR-2925); section 4 of that ADR states how a prompt injection is bounded.
The guest offers it `Read`, `Grep` and `Glob` in its workspace, web search where its model access has it, of the untyped platform tools only `get_context`, `list_tasks`, `get_task`, `get_task_messages`, `get_notifications`, `get_reference`, `read_skill`, `request_operation`, `get_operation` and `list_operations`, and by its types the browser tools that open and read a page.
It offers no file tool that writes, no `AskUserQuestion`, no browser tool that acts in a page, no work VM tool and no `dfx_debug`, and its hook refuses every withheld tool; the profile is sent with every start of the agent, also a resume.
The operation types its profile refuses are a session's own work that no local agent has as a platform action, or reach both sides through the same agent tool command (ADR-1750 section 5, gap G3).
`tests/platform/hub/agents/test_local_hosted_parity.py` fails on every new difference between the two sides (gap G6).
The rules of the role `hosted` (`05-runner.md` §8) and the topic `hosted-orchestrator` hold the fixed instructions.

**Telegram** (ADR-706).
The conversation of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator`
`orchestrator`, also when closed; ADR-706 §10) has a second channel: its user's own Telegram bot
(`telegram_bot` record) and the Telegram accounts the user linked explicitly with a one-time code (`telegram.link`).
The runner of the device that runs that orchestrator's newest main session with a device polls the bot (`05-runner.md` §17.8); a
text of a linked account's private chat goes to the guest (`POST /v1/sessions/{id}/orchestrator/telegram`), whose
agent tool signs it with the orchestrator's agent key as a `prompt` of the orchestrator's own task with `channel:
"telegram"` (`agent-platform telegram-prompt --session`: it checks with `GET /v1/me/orchestrator` that the hub names the
task as `orchestrator`, this session its newest main session and the phase `running`, `connecting` or `paused`
(`orchestrator_starting` while the main session starts or waits, else `not_orchestrator`; nothing sent), and sends through the relay with `POST /v1/tasks/{task}/prompts`, a route the hub admits for every agent of its user).
The
runner mirrors every assistant text of the session to the linked chats.
None of the lists above changes: the command is
a command line of the guest, not of the model, and the orchestrator has no tool that sends to Telegram.
That the runner
device opens the bot token and handles these texts in plaintext is the deviation from E-62 / ADR-538 named in ADR-706
("Deviation from E-62 / ADR-538 (open owner decision)"): ADR-538 already places the bridge, its token and
`telegram.link` at the central executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits
for the owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the
bridge reads the record through; the chat texts it handles are session content under
ADR-538 §4a / P7 (D-538-3).
ADR-835 widens it: the same device downloads a linked account's voice messages with the
token (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's
guest, which transcribes it offline; the transcript becomes the prompt.

**Model access** (ADR-320, change of 2026-12-04).
The orchestrator's main session runs on the platform's pool of the
first organization of its owner that the pool serves, never on the owner's own subscription
(`agent_runner.model.hosted`); a quota pause follows the pool's rules and ends by itself at the earliest release.

**Lifetime.**
A suspend of the hosted orchestrator's main session does not revoke its agent (the keys stay on the
stopped VM's disk; the guest serves the tool again once the session runs).
The runner keeps the claimed orchestrator's
state sealed under the owner's `CK` on the device and puts it into the guest of the session's next VM after a VM switch
(05-runner.md §17.7).
Stopped and failed revoke as in §11.5.

- Threat: A script in the user's unlocked tab makes the hosted session the orchestrator without a gesture
  - Protection: only the session of one of the user's own hosted orchestrators, in the user's private organization, on a platform device, with the device's signature checked; the unlocked identity signs everything anyway
  - Residual risk: the confirmation of intent by a gesture is given up for this session kind (owner's decision)
- Threat: A device of another org reads the moved state
  - Protection: sealed under the owner's `CK`, kept only on the executing device, never at the hub
  - Residual risk: `CK`-eligible devices of the owner could open a copy they obtained
- Threat: Someone else instructs the orchestrator over Telegram (ADR-706)
  - Protection: only explicitly linked Telegram accounts in a private chat; the link needs a one-time code only the signed-in user sees; the prompt is signed by the user's agent in the session and marked as coming over Telegram; a device never authors a prompt
  - Residual risk: whoever controls a linked Telegram account speaks as the user until the account is removed; Telegram sees the texts (the user confirms the notice)

## 12. Rollout and rollback

The forward migration (`0010_agent_access.sql`) is additive (a new table, nullable columns, checks `NOT VALID`) and
safe on a running database.
It is **not** fully backward compatible: the previous hub code starts on the new schema,
but
- its org export (and restore) refuses to run, because its list of exported tables does not name `hub.agent` (from the
  migration on, whether agents were used or not);
- once agents have acted, its `/audit/verify` reports the audit rows that carry `agent_id` as broken (it hashes rows
  without that key), although the chain is intact;
- it lists `agent.account_change` notifications to every client, also to the old web client, which shows them as
  unknown entries.

Everything returns to normal when the new hub runs again.
Recommended rollout: deploy hub and web build (one release),
verify (migration, `/audit/verify`, an org export, a test pairing), only then announce agent access and the guide.
Rollback: before starting the old hub, revoke all agents and keep the schema – migration 0010 is not reverted.
In one
transaction with the writer role: `DELETE FROM hub.agent WHERE state = 'open'` and `UPDATE hub.agent SET state =
'revoked', bundle_ct = NULL, revoked_at = now() WHERE state IN ('confirmed', 'active')`.
The old hub does not know agent
keys anyway; the revocation makes sure that no agent comes back to life when the new hub runs again (users pair anew).
Take the export of the window before the rollback and upgrade again as soon as possible.

Migration `0017_agent_remote_pairing.sql` (ADR-067) is additive (new columns with defaults or null, checks that every
existing row satisfies).
Before rolling the hub back behind it, revoke the unclaimed remote rows (`UPDATE hub.agent
SET state = 'revoked', bundle_ct = NULL, handover_ct = NULL, revoked_at = now() WHERE remote AND state =
'confirmed'`; open remote pairings expire in 5 minutes); the old hub ignores the columns, and an old page refuses a
remote link (it has no `c`).

Migration `0032_orchestrator_session.sql` (KOR-57 stage b) is additive (nullable columns; the handover check admits
more rows).
Before rolling the hub back behind it, revoke the session orchestrators (`UPDATE hub.agent SET state =
'revoked', revoked_reason = 'revoked', revoked_at = now(), user_ct = NULL, handover_ct = NULL, handover_sig = NULL
WHERE session_id IS NOT NULL AND state IN ('confirmed', 'active')` and `DELETE FROM hub.agent WHERE session_id IS NOT
NULL AND state = 'open'`); an older runner ignores the hint and the state field, an older page does not offer the step.

`POST /v1/agent-accounts`, the `agent` form of `recovery/finish` and the agent's `POST /v1/me/agents` (KOR-62) need no
migration: the existing columns hold an agent row that is `active` from its creation.
An older hub answers
`POST /v1/agent-accounts` `404` and refuses the unknown field `agent` of `recovery/finish` (`400 request_invalid`): the
tool reports `hub_refused` and nothing is created.
Rolling back behind KOR-62 keeps the accounts; their agents keep
working (the rows are ordinary active agents), only the move and the self-replacement wait for the new hub.
The old
hub verifies the audit chain with rows of the new action `agent.register` unchanged (verification recomputes hashes and
checks no action list); only its audit filter does not offer the action.

Migration `0087_agents_alongside.sql` (ADR-432) drops the unique index `agent_one_per_user` and makes the index
`agent_user_gen` on `(user_id, gen)` unique (the log rules and the certificates name an agent by its generation); no row
is rewritten, so existing agents, logs and records stay valid.
Rollout: hub and web of one release, then the runners
(they announce `log.agents_alongside`) and the agent tools: an agent tool of an earlier release refuses a log that holds
an `alongside` entry (`header_invalid`) and its own agent entries are refused (`409 client_outdated`) until it is
updated.
Until every active device of an organization announces `log.agents_alongside`, the hub refuses a batch that
adds an agent `alongside` there (`409 peer_outdated` with the devices; the pairing then fails with that reason and
nothing is replaced), and the new hub refuses every agent entry without `alongside` (`409 client_outdated`) - so during
the rollout a new pairing in such an organization waits for its devices, while every existing agent keeps working.
Rollback behind it: the old hub needs the index again, so first revoke all but the newest `confirmed`/`active` agent of
each user (`UPDATE hub.agent a SET state = 'revoked', revoked_reason = 'revoked', revoked_at = now(), bundle_ct = NULL
WHERE state IN ('confirmed', 'active') AND EXISTS (SELECT 1 FROM hub.agent b WHERE b.user_id = a.user_id AND b.state IN
('confirmed', 'active') AND (coalesce(b.gen, 0), b.id) > (coalesce(a.gen, 0), a.id)))`), then recreate it (the unique
index on `(user_id, gen)` may stay); a log that holds an `alongside` entry is unreadable for an older runner or web
client, so a rollback behind ADR-432 is only safe for organizations without such an entry.

The kind of access of an agent ([ADR-4880](../adr/4880-a-full-access-agent-proves-an-act-with-its-own-key.md)) is rolled out readers first: hub, web client, runners (they announce `log.agent_access`) and the agent tool read the certificate `v: 3` and the entry `agent_access`.
Only the person's key writes the entry: with the confirmation at `/connect`, or under "Connected agents" (`06-web.md` §8.3).
No pairing issues the certificate yet; only an agent that converts itself does (§5.3).
Until every active device of an organization announces the feature, the hub refuses a batch with a kind of access (`409 peer_outdated`).
Migration `20261231210000_agent_proof.sql` adds the table `hub.agent_proof`; the previous hub ignores it.

The web client is delivered by the hub itself (`agent_hub/static_routes.py`, `06-web.md` §10.1: the build is part of
the hub release; `index.html` is revalidated on every load, assets are content-hashed and integrity-checked), so a new
web client meets an older hub only during a rollback, where the old hub also serves the old client from the next page
load on.
A tab of the new client left open across a rollback is **not** reloaded automatically (the client has no
build-change check); until the user reloads, it sends `?account=1` on the notification list, which the old hub
ignores (unknown query parameters are not refused), so it keeps working.

## 13. One account model (ADR-563, rule E-55; specified, built by AUTH-04 and AUTH-07)

What changes in this document when the packages are built; until then the sections above are the built state.

- Section: §1
  - Change: The term "account of an agent alone" and the "proof method" go; "access key" (`04-crypto.md` §4.16) is a sign-in method of any account.
    "Agent" keeps meaning a delegated access of an account.
- Section: §2
  - Change: `hub.agent` keeps the delegated agents only; an access key is a method row (`hub.auth_method`, AUTH-03), never an agent row.
- Section: §3
  - Change: The account text and the recover text of an agent alone stay readable for the conversion (ADR-563 §15.3); new accounts use the key-register text of `04-crypto.md` §4.16.
    The fingerprint form is shared; the access key has its own label `access-key\0`.
- Section: §4
  - Change: `POST /v1/agent-accounts` is deprecated for one release (then `410`) in favour of `POST /v1/keys/register`; the `agent` form of `recovery/finish` becomes its `session_pub` form, after which the new access key is added as a method (`04-crypto.md` §5.14.6);
    `POST /v1/me/agents` admits a request signed by an access key or a session with a fresh proof (`04-crypto.md` §5.14.5) – for every account; `POST /v1/agent/identity` and the refusal of the old form no longer depend on a passkey (the old form is refused for every account).
- Section: §5.1–§5.4
  - Change: The pairing page asks for the fresh proof of the method the user signs in with (passkey gesture, password or key file), not only a passkey gesture.
- Section: §5.5
  - Change: Becomes registration, sign-in and recovery with an access key (`register --key`); no recovery code unless asked for (ADR-563 §9); "replacing the main orchestrator without the code" is the general pairing rule.
- Section: §6
  - Change: Exceptions as ADR-563 §10.5; no handler decides by whether an account has a passkey.
- Section: §8.4
  - Change: Tool commands for every method: `register --key`, `register --password` (handle on the command line, the password on stdin, the strength check of ADR-563 §8, the plain notice of §9), `login --password` and `login --key`, `methods list|add|remove`, `passphrase set`; the passkey commands open the browser (the `n/a` rows of the parity matrix, ADR-563 §14).
    `--own-account` stays as an alias of `--key` for one release.
- Section: §9
  - Change: The threats of an account without a passkey become those of an access key (a stolen key file is a full takeover, as a stolen password with its handle is).
