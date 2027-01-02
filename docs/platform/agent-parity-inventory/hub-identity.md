# Agent parity inventory: hub, identity and accounts

This file lists the places in the identity, account and pipeline packages of `src/agent_hub` that treat an agent of a user differently from that user.
It is an inventory of the code at commit `1d6cc9537c88efc8e22259d0ece5739630b45909`; it changes nothing by itself.
Paths are relative to `src/agent_hub/`, unless they begin with `docs/`.

The rule it measures against: an agent with full access may do what its user may do with the same rights, and being an agent is by itself no reason for a refusal or a different result.
[KONZEPT E-107](../KONZEPT.md#e-107) and [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) allow no exception.
[KONZEPT E-91](../KONZEPT.md#e-91) and [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) demand the same result for a local agent and the hosted orchestrator.

Covered packages: `http`, `auth`, `agents`, `stepconfirm`, `me`, `users`, `orgs`, `invites`, `platform`, `platformjoin`, `platformkey`, `credentials`, `model_credentials`, `vault`, `mailboxes`, `subscriptions`, `telegram`, `push`, `notifications`, `device`, `vnc`, `hostbridge`, `requests`.
Also covered: `terminal`, `support`, `billing`, `costs`, `audit`, `wraps`, `profiles`, `config_api`, `community`, `directmessages`, `attachments`, `storage`, `backup`, `loki`, `macbooking`, `measuring`, `central`, `centralbuilds`, `events`, `log` and `errors.py`.

How it was made: by searching these packages for comparisons of the kind of principal, author and actor, for the predicates named below and for refusals, and by reading the places found.
No test was run for it, so an effect described here is read from the code and not observed.

## How the hub recognises an agent with full access

- The hub stores no mark "full access".
  Full access follows from the pairing: an agent row in state `active` that the person confirmed.
- An agent signs each request with its own key under the key ID `agent.<32 hex digits>` (`agents/keys.py:42`).
- `resolve_agent` (`agents/keys.py:58`) reads the row of `hub.agent` and gives a principal of kind `agent` whose `principal_id` is the user and whose `actor_kind` is `user`.
- Its attributes are `agent_id`, `state`, `own_identity`, `in_session` and `orchestrator`.
- An unknown, open or expired pairing is `401 key_unknown`; a revoked agent or a disabled user is `401 key_revoked`.
- Handlers check the rights of `principal_id`, so rights are those of the user.

The attributes give three kinds of active agent:

- **Local agent**: `in_session` is false; it is an agent with full access.
- **Hosted orchestrator**: `orchestrator` is true, because the task of its session has the built-in profile `orchestrator`; it acts for its user (ADR-1528) and is an agent with full access.
- **Main orchestrator made from a session**: `in_session` is true and `orchestrator` is false; ADR-1750 section 5 treats it as a session (KONZEPT E-72), so it is listed as `not full access` where only it is refused.

The predicates that separate them:

- `agents/scope.py:127` `orchestrator_agent`: the hosted orchestrator.
- `agents/scope.py:134` `session_paired`: the hosted orchestrator and an orchestrator made from a session.
- `agents/scope.py:142` `steps_confirmable`: a local agent and the hosted orchestrator.
- `modes/choice.py:54` `session_agent`: an orchestrator made from a session, without the hosted orchestrator.
- `agents/identity.py:55` `actor`: the cryptographic actor, which is the agent itself when it has its own identity (ADR-082) and the user otherwise.

Every use of `session_paired` that refuses therefore also refuses the hosted orchestrator, which has full access.
A comparison with `actor(principal).kind` or `actor(principal).id` also reaches a local agent, because every agent paired since ADR-082 has its own identity.

## Verdicts

- `unintended`: a different result without a written decision that requires the person's own act.
- `kept for the person today, to be opened`: an older decision, superseded by ADR-4749, requires the person's gesture, proof or own act; the entry names the group that opens it.
- `not full access`: only an agent without full access is affected, or one the person revoked or replaced.
- `attribution`: only the record of who acted differs.
- `equal`: the code looks at the kind of principal, and the result is the same.

## Rows by package

The identifiers `U1` to `U3` and `D1` to `D22` lead to the two sections below.

### `http`

- `http/pipeline.py:138` `check_auth`: admits an active agent to every route class of the browser, apart from the two lists of `agents/scope.py`.
  - Verdict: `equal` for every route outside the lists; the lists are D1 to D13.
- `http/pipeline.py:171` `step_gated` and `http/pipeline.py:388` `_confirm_step`: hold an agent's request on a step of the person until the person confirmed it.
  - Verdict: `kept for the person today, to be opened`, D6 to D13; the needless question for three routes is U3.
- `http/pipeline.py:376`: limits requests per key, with the same number for a session and an agent (`http/limits.py:57`, `http/limits.py:59`).
  - Verdict: `equal`.
- `http/pipeline.py:401` `_check_lead`: refuses a write on a target that another orchestrator of the same user leads.
  - Verdict: outside this part; the decision is in `orchestration/gate.py` (ADR-2807).

### `auth`

- `auth/register.py:148` `begin` and `auth/register.py:187` `_shape_check`: adding a passkey needs a browser session.
  - Verdict: `kept for the person today, to be opened`, D1.
- `auth/approval_passkeys.py:267` `begin`: asks everybody for a fresh assertion of a passkey.
  - Verdict: `kept for the person today, to be opened`, D8.
- `auth/recovery.py:229`: the recovery to a new agent is refused for an account with a passkey.
  - Verdict: `kept for the person today, to be opened`, D14; the route is anonymous, so no agent with full access is refused by it.
- `auth/sessions.py:36` `end_session`: an agent that ends its session revokes itself, as a browser ends its own session.
  - Verdict: `equal`; each caller ends its own access.
- `auth/sessions.py:67` `renew_session`: changes nothing for an agent, whose key has no end to extend.
  - Verdict: `equal`.

### `agents`

- `agents/scope.py:62` `EXCEPTIONS`: refuses six routes to every agent.
  - Verdict: `kept for the person today, to be opened`, D1 to D5.
- `agents/scope.py:80` `ORCHESTRATOR_EXCEPTIONS`: nineteen steps of the person.
  - Verdict: `kept for the person today, to be opened`, D6 to D13.
- `agents/routes.py:246` `_confirm`, `agents/store.py:395` `confirm` and `agents/store.py:473` `_check_session`: refuse an agent of an account with a passkey as the confirmer of a further agent.
  - Verdict: `kept for the person today, to be opened`, D6.
- `agents/orchestrator.py:215` `_owned`, called by `request` (`agents/orchestrator.py:294`): refuses an agent that asks to make a session a main orchestrator.
  - Verdict: `kept for the person today, to be opened`, D7.
- `agents/orchestrator.py:503` `store_handover`: refuses an agent that hands a session its orchestrator access.
  - Verdict: `kept for the person today, to be opened`, D7.
- `agents/orchestrator.py:215` `_owned`, called by `view` (`agents/orchestrator.py:249`): refuses an agent that only reads the state of the same step.
  - Verdict: `unintended`, U1; **repaired** by #4749.
- `agents/hosted.py:249` `skip_gesture`: the pairing of the hosted orchestrator needs the person's browser session and no extra gesture.
  - Verdict: `kept for the person today, to be opened`, part of D6.
- `agents/identity.py:140` `apply_batches`: refuses entries that invite or that make an admin inside a confirmation or a conversion.
  - Verdict: `equal`; the browser gets the same refusal there.
- `agents/store.py:601` `convert`: converts an agent paired before ADR-082, only for an account with a passkey.
  - Verdict: `equal`; it is a route of agents alone and takes nothing from them.

### `stepconfirm`

- `stepconfirm/gate.py:255` `admit`: answers `403 confirmation_required` until the person confirmed exactly this request.
  - Verdict: `kept for the person today, to be opened`, D6 to D13, and U3 for three of the routes.
- `stepconfirm/routes.py` and `stepconfirm/person.py`: listing and declining are open to an agent, confirming is not.
  - Verdict: `kept for the person today, to be opened`, D3.

### `me`

- `me/routes.py:516` and `me/recovery_code.py:188`: the agent's signed request takes the place of the browser's assertion for a new recovery code.
  - Verdict: `equal`; the agent is refused nothing here, and the step itself is D10.

### `orgs` and `invites`

- `orgs/routes.py:504` `admin_gate`, also called by `invites/routes.py:77`: the hosted orchestrator needs the person's confirmation for an entry that makes an admin.
  - Verdict: `kept for the person today, to be opened`, D15.
- `orgs/routes.py:518` `_trust_gate`: the confirmation of an organization needs the person's confirmation.
  - Verdict: `kept for the person today, to be opened`, D16.
- `orgs/append.py:97` `browser_refuses`: refuses invitations and device joins on the log route.
  - Verdict: `equal`; it does not look at who asks.
- `orgs/append.py:171` `authored`: an entry is signed by the agent or, for a user, by the user.
  - Verdict: `attribution`.

### `credentials` and `subscriptions`

- `credentials/orgkas.py:116` `admit`, used by `credentials/routes.py:782`, `:802`, `:846` and `:896`: refuses the hosted orchestrator the organization's mail provider login (KAS).
  - Verdict: `kept for the person today, to be opened`, D17.
- `credentials/routes.py:860` `reveal_org_kas`: refuses every agent with its own identity, also a local one.
  - Verdict: `kept for the person today, to be opened`, D18.
- `subscriptions/orgowned.py:899` `_open_rotation`, used by `subscriptions/routes.py:1879`, `:1914` and `:1944`: refuses the hosted orchestrator the rotation of an organization's key while the organization holds that login.
  - Verdict: `kept for the person today, to be opened`, D17.
- `subscriptions/routes.py:1611`: leaves that login out of the list for the hosted orchestrator, inside a `200` answer and without a word about it.
  - Verdict: `kept for the person today, to be opened`, D17.
- `credentials/routes.py:315` and `credentials/routes.py:346`: refuse the documents of the orchestrators' mission, or leave them out of the list, for `session_agent` alone.
  - Verdict: `not full access`; a local agent and the hosted orchestrator read and write them.
- `credentials/routes.py:327` `user_author`: names the agent as author of a record and checks its certificate.
  - Verdict: `attribution`.
- `subscriptions/orgowned.py:815` and `subscriptions/orgowned.py:999`: store the agent beside the user.
  - Verdict: `attribution`.

### `vnc`, `terminal` and `requests`

- `vnc/routes.py:81` `require_computer`, called by `requests/routes.py:210`: refuses `vnc.open` of an agent paired to a session, also of the hosted orchestrator.
  - Verdict: `kept for the person today, to be opened`, D19.
- `vnc/routes.py:75` `holder` and `vnc/routes.py:88` `client_row`: an agent joins only the screen it asked for itself.
  - Verdict: `kept for the person today, to be opened`, D20.
- `terminal/routes.py:65` `client_side`: compares the user of the request, not the key that signed it.
  - Verdict: `equal`.
- `requests/store.py:627`: checks the signature of an agent under the agent's key and the right of its user.
  - Verdict: `equal`.

### `hostbridge`

- `hostbridge/service.py:350` `require_personal`: refuses the hosted orchestrator the switch, the work and the releases of the laptop bridge.
  - Verdict: `kept for the person today, to be opened`, D21.
- `hostbridge/routes.py:118` `_agent`: refuses the browser of the person, because only the agent tool on the laptop serves the bridge.
  - Verdict: `equal` for this inventory; the restriction is on the person's side.

### `community` and `directmessages`

- `community/store.py:174` `reader` and `community/store.py:409` `mark_read`: count unread messages and the read position for the agent apart from its user.
  - Verdict: `unintended`, U2; **repaired** by #4749.
- `community/routes.py:102` `community_id`: an agent joins, asks for the key and posts as a member of its own.
  - Verdict: `attribution`; ADR-082 section 1 makes it an author of its own, and it asks for the key like any member.
- `community/store.py:113` `is_muted`, `community/store.py:371` `delete` and `community/routes.py:314`: a mute, a deletion, the moderator's right and the limit count for the person.
  - Verdict: `equal`.
- `directmessages/store.py:195`: takes the person an agent acts for as the sender.
  - Verdict: `equal`.

### `log`, `events` and `wraps`

- `log/state.py:188` `acting`: gives an agent every right of its user, among them the admin's.
  - Verdict: `equal`.
- `log/verify.py:575` `_agent_add`: an agent adds itself, never another agent.
  - Verdict: `kept for the person today, to be opened`, part of D6.
- `log/wraps.py:88` `anchored` and `log/wraps.py:113` `cred_readers`: a membership joined through an agent loses its consent when that agent is revoked.
  - Verdict: `not full access`, D22: only a revoked agent is concerned.
- `log/wraps.py:113` `cred_readers` and `wraps/catchup.py:94` `catch_up`: an agent reads and fills what its user reads and fills.
  - Verdict: `equal`.
- `events/store.py:510`: stores `author_kind` `agent` and the agent's ID as author, and the user as the actor of the audit row.
  - Verdict: `attribution`.
  - Note: every reader that accepts only `author_kind` `user` turns this into a restriction, as `mergepolicy/constraints.py` did before #4743.

### Packages without a restriction

- `notifications/rules.py:131`, `:261`, `:299` and `:646`, `billing/outbox.py:129` and `costs/attribution.py:28` take an agent as its user.
  - Verdict: `equal`.
- `vault`, `mailboxes`, `telegram`, `push`, `support`, `attachments`, `users`, `profiles`, `loki`, `macbooking`, `platform`, `config_api` and `model_credentials` decide on the user's ID alone.
  - Verdict: `equal`; the steps of the vault and the mailboxes that need the person are in D11 and D12.
- `device`, `platformjoin`, `platformkey`, `central`, `centralbuilds`, `measuring`, `storage` and `backup` hold no comparison that separates an agent from its user.
  - Verdict: `equal`.

## Unintended restrictions

U1 and U2 are repaired by #4749; their entries describe the code before it, and the last line of each names the repair.

### U1: an agent may not read the state of a session's orchestrator pairing

- Place: `agents/orchestrator.py:215` `_owned`, through `view` (`agents/orchestrator.py:249`) and `_person` (`agents/routes.py:426`).
- Route: `GET /v1/sessions/{session}/orchestrator`.
- What the code does: it gives the task owner's browser the answer and every agent of the same person `403 forbidden`.
- Effect: an agent cannot tell its user whether a session can become a main orchestrator, why not, or how far a pairing is.
- Why no exception: [ADR-082](../adr/082-agent-own-identity.md) section 6.4 names the request and the confirmation as the person's, and not the read.
- Note: the route's entry in section 4 of [11-agent-access.md](../spec/11-agent-access.md) names the browser session, without a reason for the read.
- **Repaired** by #4749: `view` (`agents/orchestrator.py`) takes the owner's agent with full access like the owner; an agent that acts as a session stays refused, and `request` and `store_handover` keep their check (D7).

### U2: the community counts an agent's unread messages apart from its user's

- Place: `community/store.py:174` `reader` and `community/store.py:409` `mark_read`, with the ID of `community/routes.py:102` `community_id`.
- Routes: `GET /v1/community`, `GET /v1/community/messages`, `PUT /v1/community/read` and `DELETE /v1/community/messages/{id}`.
- What the code does: `unread`, `last_read_seq` and `posted` are read for the ID of the agent, not for the person.
- Effect: the user's own messages count as unread for the agent, and the agent's messages as unread for the user.
- Effect: an agent asked to mark the community as read moves only its own position, so the user's count stays, although the answer is a success.
- Effect: `PUT /v1/community/read` answers `409 community_not_member` when the user joined and the agent did not.
- Why no exception: ADR-082 section 1 gives the agent its own authorship and key in the community, and names no reading position of its own.
- Note: [14-community.md](../spec/14-community.md) section 4.1 calls these values the reader's figures and gives no reason to keep them apart from the user's.
- What stays: join, the key and the author of a message remain the agent's own; 14-community.md names the figures as the person's.
- **Repaired** by #4749 in `community/store.py`: `reader` and `mark_read` count for the person, so the user and their agents with full access have one read position and the same figures; an agent that acts as a session reads alone.

### U3: the person is asked for a confirmation that cannot have an effect

- Place: `agents/scope.py:150` `needs_confirmation` with `http/pipeline.py:388` `_confirm_step`, before the refusals of `agents/routes.py:246`, `agents/orchestrator.py:215` and `agents/orchestrator.py:503`.
- Routes: `POST /v1/me/agents`, `POST /v1/sessions/{session}/orchestrator` and `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover`.
- What the code does: while the feature `step_confirmation` is on, an agent of an account with a passkey gets `403 confirmation_required`; after the person confirmed, the repeated request reaches a handler that refuses every such agent.
- Effect: the person opens the web page and gives a passkey gesture, and the agent still gets a bare `403 forbidden`.
- Note: ADR-1750 section 5 records that the handler's answer stays the same after the confirmation.
  It does not say why the person is asked first; the refusal itself is to be opened (D6 and D7).
- Repair: group A opens the three routes to the agent's own signature (ADR-4749 A1 and A3), and the question to the person goes with it.

## Kept for the person today, to be opened

Opened since by [ADR-5003](../adr/5003-the-steps-on-agents-sign-in-and-keys-are-open-to-the-full-access-agent.md): confirming and revoking agents (D6), making a session a main orchestrator (D7), removing a passkey (of D8), the rotation of the account's key (of D10), D11, D12, D14, D15 and D16.
The entries below describe the state this inventory found.

Each entry has four facts: what it blocks, which decision set it, what it protects, and what would change without it.
Each names the group and the entry of ADR-4749 section 4 that opens it.
D22 is the one entry that stays: it protects against a revoked agent and restricts no active one.

D6 to D13 are the entries of `ORCHESTRATOR_EXCEPTIONS`.
While the feature `step_confirmation` is on, a local agent and the hosted orchestrator of an account with a passkey both need the person's confirmation of exactly that request.
While it is off, a local agent is admitted and the hosted orchestrator is refused; ADR-1750 section 4 calls that difference its open gap G1 and no permanent exception.
An act on GitHub (D13) needs the confirmation in every case.

### D1: adding a passkey

- Group: A (A4).
- Place: `agents/scope.py:63` and `:64`, `auth/register.py:148` and `:187`.
- Routes: `POST /v1/passkeys/register/begin` and `POST /v1/passkeys/register/finish`.
- Blocks: every agent, from creating a passkey of the account.
- Decision: [ADR-056](../adr/056-delegated-agent-access.md) section 4 and 11-agent-access.md section 6.
- Protects: the account's sign-in methods, because the ceremony needs the person's authenticator.
- Without it: the request would reach a ceremony an agent cannot complete, or an agent could add a sign-in method of its own.

### D2: the assertion before a new recovery code

- Group: A (A6).
- Place: `agents/scope.py:65`.
- Route: `POST /v1/me/recovery/begin`.
- Blocks: every agent, from starting the passkey assertion.
- Decision: ADR-056 section 4 and 11-agent-access.md section 6.
- Protects: the ceremony of the authenticator; an agent uses its signed request on `PUT /v1/me/bundles/recovery` instead.
- Without it: an agent could open a ceremony it cannot finish; it would gain nothing.

### D3: confirming a step of the person

- Group: A (A10).
- Place: `agents/scope.py:67`.
- Route: `POST /v1/me/step-confirmations/{confirmation_id}/confirm`.
- Blocks: every agent, from confirming its own or another agent's step.
- Decision: ADR-1750 section 5, the decision on gap G1.
- Protects: the person's fresh passkey gesture behind D6 to D13, D15 and D16.
- Without it: an agent would confirm itself, and those steps would have no control left.

### D4: approving a release of this repository

- Group: B (B1).
- Place: `agents/scope.py:69`.
- Route: `POST /v1/workgroups/{wg}/release-approvals`.
- Blocks: every agent, from giving the approval that orders the merge and the rollout.
- Decision: [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) sections 4 and 5, with ADR-849 section 5.
- Protects: production, through the assertion of the person's own passkey.
- Without it: the route would be open to an agent, and only the check of the passkey's signature would stand before a release.

### D5: the pass of the web page to a screen

- Group: D (D1).
- Place: `agents/scope.py:74`.
- Route: `POST /v1/vnc/{request}/passes`.
- Blocks: every agent, from getting the one-time pass to a screen the person's page opened.
- Decision: [ADR-106](../adr/106-vnc-when-a-human-is-needed.md) section 3a.
- Protects: the screen the person opened in the web; an agent opens a screen by its own request (section 3b).
- Without it: an agent could take the connection the person started for themselves.

### D6: confirming and revoking agents

- Group: A (A1 and A2).
- Place: `agents/scope.py:81` to `:83`, `agents/routes.py:246`, `agents/store.py:395` and `:473`, `agents/hosted.py:249`, `log/verify.py:575`.
- Routes: `POST /v1/me/agents`, `DELETE /v1/me/agents` and `DELETE /v1/me/agents/{agent_id}`.
- Blocks: the confirmation of a further agent for every agent of an account with a passkey, also after the person's confirmation; the revocations until the person confirmed them.
- Decision: ADR-082 sections 1, 6.4, 7 and 8, 11-agent-access.md section 6, [ADR-1528](../adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 and ADR-1750 section 5.
- Protects: who gets full access to the account; the certificate of a new agent is signed with the user's identity, which an agent does not hold.
- Without it: one agent could admit further agents, or cut off the person's others, without the person.

### D7: making a session a main orchestrator

- Group: A (A3).
- Place: `agents/scope.py:111` and `:115`, `agents/orchestrator.py:215` and `:503`.
- Routes: `POST /v1/sessions/{session}/orchestrator` and `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover`.
- Blocks: every agent, also after the person's confirmation.
- Decision: ADR-082 sections 6.4 and 8, and 11-agent-access.md section 11.
- Protects: that a session never makes itself the user's orchestrator; the handover also needs a signature of the user's identity.
- Without it: a session could start the way to the user's full access by itself.

### D8: passkeys and approval keys of the account

- Group: A (A5) and B (B2).
- Place: `agents/scope.py:85` to `:91`, `auth/approval_passkeys.py:267`.
- Routes: `DELETE /v1/passkeys/{credential_id}`, `POST /v1/me/approval-passkeys/register/begin`, `POST /v1/me/approval-passkeys/register/finish` and `DELETE /v1/me/approval-passkeys/{credential_id}`.
- Blocks: the four steps until the person confirmed; adding a key also needs the person's authenticator.
- Decision: ADR-1528 section 3, ADR-1750 section 5 and [ADR-849](../adr/849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5.
- Protects: the account's sign-in and the keys that approve production.
- Without it: an agent could remove the person's keys on its own word.

### D9: deploy targets and their signatures

- Group: B (B3 and B4).
- Place: `agents/scope.py:93` and `:95`.
- Routes: `POST /v1/workgroups/{wg}/deploy-targets` and `POST /v1/deploy-targets/{id}/signatures`.
- Blocks: both writes until the person confirmed.
- Decision: ADR-849 sections 3 and 4, and its rule that sessions and automation never sign.
- Protects: who may approve production, and the approval itself.
- Without it: an agent could register the keys of a production device or store an approval without the person.

### D10: key bundles and the rotation of the account's key

- Group: A (A6 and A7).
- Place: `agents/scope.py:97` and `:99`.
- Routes: `PUT /v1/me/bundles/{slot}` and `POST /v1/me/credentials/rotate`.
- Blocks: both writes until the person confirmed, among them a new recovery code.
- Decision: ADR-1528 section 3 and ADR-1750 section 5.
- Protects: the account's recovery and the key over all its credentials.
- Without it: an agent could replace the recovery, so that the person's code opens nothing any more.

### D11: the owner's confirmation of a held message, mail or session

- Group: A (A11).
- Place: `agents/scope.py:101` and `:103`.
- Routes: `PUT /v1/vault/items/{id}/confirmations/{operation}` and `PUT /v1/vault/items/{id}/vm/sessions/{session}`.
- Blocks: both decisions until the person confirmed.
- Decision: ADR-1528 section 3 and [ADR-904](../adr/904-hosted-session-with-the-owners-full-capabilities.md) section 7, decision 9.
- Protects: the owner's own approval of what leaves in their name and of who uses their key.
- Without it: an agent would approve what another agent of the same person is held for.

### D12: the settings of those confirmations

- Group: A (A12).
- Place: `agents/scope.py:105` to `:109`.
- Routes: `PUT /v1/vault/items/{id}/vm`, `PUT /v1/vault/items/{id}/send` and `PUT /v1/mailboxes/{id}/write`.
- Blocks: the three settings until the person confirmed.
- Decision: ADR-1528 section 3 and ADR-1750 section 5.
- Protects: the approvals of D11, which these settings switch off.
- Without it: an agent could switch the approval off and then need none.

### D13: an act on GitHub as the person

- Group: C (C1); **repaired** by #4990: an agent with full access signs the act itself (`agents/scope.py` `SELF_SIGNED`, `personacts/store.py` `_signs`), and the rest of this entry describes the code before.
- Place: `agents/scope.py:113`; the refusal is in `personacts/routes.py:121`, outside this part.
- Route: `POST /v1/orgs/{org}/person-acts`.
- Blocks: the act until the person confirmed it, always, and for an account without a passkey altogether (`human_only`).
- Decision: [ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md), section "The command line".
- Protects: acts past the platform's conditions in the person's own name, which the person's identity signs.
- Without it: an agent could pass over the merge conditions in the person's name.

### D14: recovery to a new agent of an account with a passkey

- Group: A (A6).
- Place: `auth/recovery.py:229`.
- Route: `POST /v1/recovery/finish` with `agent`.
- Blocks: whoever holds the recovery code, from pairing a new agent directly to such an account.
- Decision: 11-agent-access.md section 4 and ADR-071 section 3.
- Protects: that a new agent of a person's account needs the person's approval (D6).
- Without it: the recovery code alone would give an agent full access.

### D15: a new admin, asked by the hosted orchestrator

- Group: A (A8).
- Place: `orgs/routes.py:504` `admin_gate`.
- Routes: `POST /v1/orgs/{org}/log` and `POST /v1/orgs/{org}/invites`, for an entry that makes an admin.
- Blocks: the hosted orchestrator until the person confirmed; `403 human_only` where no confirmation is possible.
- Decision: ADR-1528 section 3, and ADR-1750 section 5, which kept the difference to a local agent on purpose.
- Protects: the organization, because an admin has every right in it and reads its key.
- Without it: the hosted orchestrator could make an admin alone, as a local agent can today.

### D16: confirming an organization

- Group: A (A9).
- Place: `orgs/routes.py:518` `_trust_gate`.
- Route: `POST /v1/orgs/{org}/log` with a `trust` entry.
- Blocks: an agent until the person confirmed; with the feature off only an agent paired to a session.
- Decision: ADR-082 section 9.1, ADR-1528 section 3 and ADR-1750 section 5.
- Protects: the account's credential key, which goes to that organization's devices afterwards.
- Without it: an agent could give devices of an organization the person's credentials.

### D17: the organization's KAS login and the hosted orchestrator

- Group: D (D6).
- Place: `credentials/orgkas.py:116`, `subscriptions/orgowned.py:899` and `subscriptions/routes.py:1611`.
- Routes: `GET`, `PUT` and `DELETE /v1/orgs/{org}/kas`, `POST /v1/orgs/{org}/kas/move`, and the list `GET /v1/orgs/{org}/subscriptions`.
- Routes of the rotation: `POST /v1/orgs/{org}/credentials/rotate`, `POST /v1/orgs/{org}/credentials/rotations/{id}/records` and `POST /v1/orgs/{org}/credentials/rotations/{id}/finish`.
- Blocks: the hosted orchestrator with `403 human_only`, and leaves the login out of the list; a local agent is admitted.
- Decision: [ADR-418](../adr/418-subscription-mailboxes-from-kas.md) section "Never to a session"; ADR-1750 section 5 names it as still open of gap G1.
- Protects: the password over all mailboxes of the organization from every platform session.
- Without it: the sealed login would reach the machine a session runs on, and the session could open it.

### D18: showing the organization's KAS password

- Group: D (D5).
- Place: `credentials/routes.py:860` `reveal_org_kas`.
- Route: `POST /v1/orgs/{org}/kas/reveal`.
- Blocks: every agent with its own identity, local and hosted, with `403 human_only`.
- Decision: ADR-418, the amendment of 2026-12-23 that shows the password only to the person's own identity.
- Protects: the password in the clear, and the audit row that says the person saw it.
- Without it: an agent could show the password on its terminal, and the audit would record that as shown to the person.
- Note: ADR-418 states that a local admin's agent can technically open the sealed record, so this is a rule for clients and no cryptographic barrier.

### D19: opening a screen from a session

- Group: D (D3).
- Place: `vnc/routes.py:81` `require_computer`, called by `requests/routes.py:210`.
- Route: `POST /v1/device-requests` with the kind `vnc.open`.
- Blocks: the hosted orchestrator with `403 human_only`; a local agent is admitted.
- Decision: ADR-106 section 3b; ADR-1750 section 5 names `vnc` as still open of gap G1.
- Protects: the step meant for the person, because the viewer opens on the computer the tool runs on and a session has none of the person's.
- Without it: a screen would open where no person sees it.

### D20: a screen somebody else asked for

- Group: D (D2).
- Place: `vnc/routes.py:75` and `:88`.
- Route: `GET /v1/vnc/{request}`.
- Blocks: an agent, from joining a screen the person's web session or another agent opened.
- Decision: ADR-106 section 3b.
- Protects: that a screen belongs to the one who asked for it; the agent opens its own by its own request.
- Without it: an agent could take over a running view of the person.

### D21: the laptop bridge

- Group: D (D4).
- Place: `hostbridge/service.py:350` `require_personal`.
- Routes: `PUT /v1/me/host`, `POST /v1/me/host/poll`, `POST /v1/me/host/answer` and `PUT /v1/workgroups/{wg}/host`.
- Blocks: the hosted orchestrator with `403 personal_agent_only`; a local agent is admitted.
- Decision: ADR-904 section 4 and ADR-1528 section 3; ADR-1750 section 2 puts the setup of the bridge outside the parity.
- Protects: the person's laptop, so that no session opens the way to it for itself.
- Without it: a session could switch the bridge on, release it to a workgroup and answer in the laptop's place.

### D22: a membership joined through an agent that was revoked

- Verdict: `not full access`; no group opens it, because it restricts no active agent.
- Place: `log/wraps.py:88` `anchored` and `log/wraps.py:97` `unconfirmed`.
- Routes: every route that stores or lists wraps of the account's key, such as `POST /v1/wraps` and `GET /v1/orgs/{org}/catch-up`.
- Blocks: after the revocation, that organization's devices get no new credential key of the user until the membership is confirmed; an active agent is not affected.
- Decision: ADR-082 section 9.1 as amended, and [ADR-432](../adr/432-any-number-of-orchestrators.md).
- Protects: the person's credentials from an organization that only a revoked agent joined.
- Without it: a stolen agent key could join an organization, and its devices would go on receiving the credentials after the revocation.

## Attribution

These places only record the agent beside its user and refuse nothing: `agents/identity.py:55`, `events/store.py:510`, `http/pipeline.py:111`, `http/readlog.py:242`, `http/writelog.py:105`, `me/routes.py:516`, `audit/chain.py`, `audit/agents.py`, `audit/query.py:691` and `credentials/routes.py:327`.
`agents/notify.py` `account_change` tells the user about a change of the account an agent made; the change itself is done.

## Seen outside this part

These lines name places other parts of the inventory cover; they are not analysed here.

- `mergepolicy/constraints.py` `publish`: accepted only events with `author_kind` `user`; **repaired** by #4743, which also takes an event the author's own connected agent wrote.
- `automation/engine.py:179` `_person`: a change an agent made counts as a change by no person, so rules for "a person" or "the one who made the change" passed over it without a message; **repaired** by #4749, see [hub-work.md](hub-work.md).
- `modes/choice.py:54` `session_agent`: refuses `mode_needs_instruction` only to an orchestrator made from a session.
- `orchestration/gate.py`: refuses an orchestrator's write on what another orchestrator of the same user leads (ADR-2807).
- `personacts/routes.py:121`: `human_only` without the person's confirmation (D13); **repaired** by #4990 for an agent that signs the act itself.
