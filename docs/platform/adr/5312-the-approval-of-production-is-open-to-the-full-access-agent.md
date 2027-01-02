# ADR-5312: The approval of production is open to the agent with full access

Status: Accepted (implements group B of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4); amends [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 1 to 6 and [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) sections 2, 4, 5 and 13 for the steps named here.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91), [E-72](../KONZEPT.md#e-72), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: A person's own agent with full access registers an approval key, registers a deploy device, signs a deploy and approves a release, each with a proof of its own key.
  Everything it registers or approves is bound to it, recorded as its act, told to the person at once and counts only while the agent is active.
  Nobody else gains anything.

(Numbered after its pull request, `adr/README.md`.)

## The rule

An agent to which its person has given full access can do everything on the platform that its person can do, with exactly the person's rights.
Where the person proves a step with a passkey, the agent makes no gesture: the hub accepts the agent's own signature, made with its key under full access ([ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)).
A passkey of the person is never copied, a gesture is never imitated, and an act of an agent is never recorded as a gesture of the person.
An ordinary session, a subagent and an orchestrator made from a session keep their limits (rule E-72).

## Decision

### 1. The steps

`agent_hub.agents.scope.PRODUCTION_STEPS` names the routes of this group and the act of each.
The request gate admits on them the person's active agent with full access: a locally connected agent, or the hosted orchestrator.
Every other agent paired to a session is refused there (`403 forbidden`).
The person's step confirmation decides none of them.

| Step | Route | The agent's proof |
|---|---|---|
| B2, an approval key | `POST /v1/me/approval-passkeys/register/begin` and `/finish`, `DELETE /v1/me/approval-passkeys/{credential_id}` | the proof of ADR-4880 over its own key |
| B3, a deploy device | `POST /v1/workgroups/{wg}/deploy-targets` | the signature of its request |
| B4, a deploy signature | `POST /v1/deploy-targets/{id}/signatures` | the signature of its request, and inside the sealed entry the signature of its approval key |
| B1, a release approval | `POST /v1/workgroups/{wg}/release-approvals` | the signature of its approval key over the release text, and the proof of ADR-4880 over the same text |
| B5, the canary of a release | `POST /v1/tasks` with `release_request` | the approval of B1 |

### 2. One check inside each step

`agent_hub.agents.production.taken` runs in the transaction of the step, after the step locked its own rows.
It asks `require_active_full` of ADR-4880, which takes the audit lock and then holds the agent's row until the commit.
So the order of the locks is the one of ADR-4880 section 2, and a revocation comes either before the step, which is then refused and leaves nothing behind, or after it.
It writes the audit row `agent.proof` with `proof: agent_key`, the person as the actor and the agent beside them, and it returns the notification `agent_act` for the person.
The caller publishes the notification after its commit, so informing the person neither delays nor stops the step.
For a browser session `taken` does nothing.

### 3. What an agent makes is bound to it and ends with it

Each thing an agent registers or approves stores the agent's ID and generation:

- the approval key in the agent's own row (`hub.agent.approval_key_at`),
- a deploy device in `hub.deploy_target.made_by_agent` and `made_by_gen`,
- a deploy signature in `hub.deploy_entry.by_agent` and `by_gen`,
- a release approval in `hub.release_approval.agent_id`, `agent_gen` and `proof_id`.

A bound row counts only while its agent is active with that generation.
Every reader asks for the agent's row in the same statement (`production.alive`), and nothing is copied out of it.
The revocation of the agent therefore ends all of it in its own transaction, by the one update of the agent's row, on every way an agent is revoked.
No second statement can be forgotten, none takes a lock against the order of ADR-4880, and the approval tables stay append-only (rule E-66).

What ends:

- **The approval key.** It is no approval key any more; no approval of it counts.
- **A deploy device.** It reads as retired from the moment of the revocation: it takes no entry, authenticates no device and is no target of a release.
- **A deploy signature.** The hub hands the entry to no reader and no device any more, and it delivers no release approval.
- **A release approval whose merge or rollout has not happened.** It counts no longer, at the approval route, at the executor's check right before its write and for the canary.
  A merge the executor has written stays.

### 4. The approval key of an agent (B2)

A person approves with a passkey.
An agent approves with its own signing key, the one its certificate names; it makes no new key and holds none of the person.

- `register/begin {own_key: true}` of an agent answers a challenge of ADR-4880 over the agent, its key and its person instead of creation options.
  Every other body gets the answer a person gets, and a person who sends `own_key` is refused (`400 request_invalid`).
- `register/finish {proof_id, signature}` takes the signature and marks the agent's key as its approval key.
- The key's public form is an `ssh-ed25519` line, and its fingerprint is the one of that line.
  `GET /v1/me/approval-passkeys?agent_keys=true` lists it under `agent_keys` with the agent it belongs to.
  Without that query the answer keeps exactly the fields its clients check, and so do the answers of a deploy target and of a release request: an agent's approval is told apart by the fingerprint of its key and by the audit row.
- `DELETE /v1/me/approval-passkeys/{credential_id}` retires it; its credential ID is the SHA-256 of its key blob.
  An agent also retires a dedicated approval passkey of its person through this route.
- A key the platform registers counts nowhere by itself.
  The receiving device lists the keys it takes, and its operator writes that list by hand, for a person's key as for an agent's (ADR-4749 section 6).
  The hub counts an agent's approval only when the operator's copy of that list names the agent's key for the namespace `dfx-deploy-prd` (`release.trust`, a line of the type `ssh-ed25519`).

The person cannot take an agent's key over.
The private key stays with the agent, so a key that outlived its agent would be a key in the hands of a revoked agent.
The person registers a key of their own instead.

### 5. A deploy device (B3)

An agent registers a deploy target through the same route, and the target is bound to it.

`PUT /v1/deploy-targets/{id}/ask` with `take_over: true` is the step that lets a target outlive the agent.
It is an explicit field of the request, so no change of the ask takes a target over by the way, and such a request changes nothing else.
A member who writes the workgroup takes the target over, and it is theirs from then on (`taken_over_by`, `taken_over_at`).
An agent that takes a target over binds it to itself, so it then ends with that agent.
Only a target that is neither retired nor ended is taken over; an ended one is registered again.

### 6. A deploy signature (B4)

The hub stores sealed entries and opens none.
What the device verifies is the signature inside the entry, and the agent makes it with its approval key: an SSHSIG of the type `ssh-ed25519` in the namespace `dfx-deploy-prd` over the request text.
The request text names the target, the commit, a nonce and its end, so one signature holds for one request.

The hub takes a signature entry from an agent only when its `fingerprint` is the one of that agent's own active approval key (`403 forbidden`, `key_not_own`).
An agent therefore never stores an entry in the name of a passkey.

The own key of an agent signs one request of a target once.
A target holds one signature entry of that key per request: a further one is refused (`409 conflict`, `key_signed`), whoever counts the first one, and the same entry sent again answers its `seq`.
The agent tool refuses the second signature before it signs (`deploy_refused`, `key_signed`).

### 7. A release approval (B1) and its canary (B5)

The agent sends the same body as the person without `credential_id`, in two rounds on the same route.

1. Without `signature` and `agent_proof` the hub checks the caller's right and the release text and answers a challenge of ADR-4880: the act `release_approve`, the target `<org>/<request>` and the SHA-256 of the exact text.
2. With both the hub runs every check of the person's approval.
   `signature` is the SSHSIG of the agent's approval key over the release text in the namespace `dfx-deploy-prd`, the form every device that verifies with the operator's list reads.
   `agent_proof {proof_id, signature}` is the agent's signature over the challenge, taken once; it stands in the place of the passkey's gesture.
3. The approval counts under the fingerprint of the agent's approval key.
   That key must be the agent's active approval key (`400 credential_invalid`), the operator's list must name it (`403 forbidden`, `key_not_allowlisted`), and the agent itself must have stored the sealed signature entry in the device's mailbox (`409 conflict`, `signature_undelivered`).
4. The executor's check right before its write verifies the stored SSHSIG again with the agent's own key over the release text, and asks that the agent is still active.

A person and their agent are one approver, never two: an approval of an agent adds none beside an approval its person gave with a key of their own.

The canary task of a release needs an approval of the caller that counts now; an agent's approval counts for its person.

The person cannot take an approval of an agent over.
It is a signature of the agent's key, and recording it as the person's own would make an act of an agent a gesture of the person.
The person approves the same request with a key of their own; both approvals stand side by side.

### 8. Nobody else passes

- **Another user, and the agent of another person.** Every row is read with the person the request acts for; a proof, a key or an entry of another person is unknown (`404 not_found`) or does not verify.
- **Another organization.** The target of a release approval names the organization, so its proof holds there alone (ADR-4880 section 3).
- **An ordinary session, a subagent, an orchestrator made from a session.** The gate refuses them the routes of `PRODUCTION_STEPS`, and `taken` would refuse them as well.
- **A revoked agent.** Its requests are refused (`401 key_revoked`), its open challenges are void, and what it made counts no longer (section 3).
- **A replayed request.** A request nonce is used once, and a challenge is acted on once.
- **An altered request.** The request signature covers the whole body, and the proof covers the act, the target and the SHA-256 of the content; another text does not verify.

### 9. A receiver asks the hub before it acts on an agent's signature

**The rule.**
A device that receives a signature of an agent asks the hub for the standing of that agent before it acts on the signature.
It does not act when the hub answers that the agent is revoked, and it does not act when the hub does not answer.
The hub's answer only ever holds an act back: what the device does, for whom and on which text follows from what the device verified itself.

This is the hub's own statement that ADR-4880 names as the follow-up of its open point O2, for the steps of this group.
The checks of ADR-4880 section 7 stay beside it: the device's own organization, its own clock, its own memory of the challenges it took and the verified log of its organization.

**The central executor and the GitHub approval of a release** (`agent_runner.github.release_review`).
The agent hands the sealed request of the review in with its approval, signed by itself.
The executor takes it only when all of this holds:

1. The executor names the organization itself: the one whose record of the platform's GitHub App it writes with.
2. The verified log of that organization proves the sender as an active agent of this active person with the access `full`, and no verified log of the person revokes it (`require_full_agent`).
   A log that proves no kind of access passes nobody.
3. The agent's statement for the act `release_approve` verifies with the agent's key of that log over what the executor builds itself: its organization, the request of the release text and the SHA-256 of that text, on the executor's clock and once (`require_full_act`).
4. The key of the body is the agent's key of the log, and its SSHSIG verifies over exactly the release text.
5. Before every write the executor asks the hub (`POST /v1/device/requests/{id}/release-review`).
   The hub serves the request of a revoked agent no longer, so the answer is a refusal and nothing is written; without an answer nothing is written either.
   The answer names the agent and the generation the approval is stored with, and the executor writes only when both are those of the agent its log proves.
   When the agent's approval counts no longer (its key is no approval key any more, or the operator's list names it no longer) the hub answers `ended` with `unapproved`.

A request in the form of a person from an agent, and one in the form of an agent from a person, is `review_invalid`.

**A deploy device and a signature entry.**
The hub hands out no signature entry of a revoked agent (section 3).
A device that verifies approvals itself reads its mailbox again right before it acts and acts only on the entries of that answer; without an answer it does not act.
Its own list of keys and its own clock decide as before, and its operator removes the line of an agent's key when the agent is revoked.

**A reader of a mailbox** (`agent_hub.deploy.approval`, the agent tool's `deploy pending`, `deploy sign` and `deploy sign-own`, and the approval page of the web client, `web/src/core/deploy/approval.ts`).
The signature of an agent's own key counts only for an agent with full access that the reader's own verified log proves as active and unrevoked (`agent_unproven` otherwise).
While a log of the person is missing, no key of an agent counts, and the reason is `log_unavailable`, never `agent_unproven`.
The approval page counts its "signatures on the platform" by the same rule, from the verified logs of the person in front of it and never from an answer of the hub.

**No answer is never a refusal of the agent.**
A receiver that gets no answer does not act, and it names what it could not reach as the reason: the central executor ends `review_unreachable` when the hub does not answer or when it holds no verified log of its organization, and a reader of a mailbox says `log_unavailable`.
Neither reports a lack of rights, a revocation or an invalid request for it, because what could not be read proves nothing against anybody.

### 10. The commands of the agent tool

The agent takes every step of this group with its own key, without a prompt on a terminal, without a key file and without a browser (`agent_platform.ownkey`):

| Step | Command |
|---|---|
| B2, an approval key | `release key-register`, `release key-retire`; `release keys` lists |
| B3, a deploy device | `deploy target-add` |
| B4, a deploy signature | `deploy sign-own <request ID>` |
| B1, a release approval | `release approve --wg --pull` |
| B5, the canary of a release | `release canary --wg --pull` |

The tool signs a challenge of the hub only when its act, its target, its person, its agent and the SHA-256 of its content are the tool's own values for the step.
`release approve` stores the agent's sealed signature entry in the device's mailbox, answers the challenge and hands in the request of the GitHub approval, sealed to the central executor the hub prefers and signed by the agent.

### 11. Who states the kind of access

The receivers of section 9 take the signature of an agent once the log of their organization states its kind of access.
Only the person's own key states it, and the person states it once at most, never per step:

- The person's browser signs the entry `agent_access {subject, access: full}` with the person's own key, log by log (`grantFullAccess`, `web/src/core/agents/grant.ts`): with the confirmation of a pairing itself (`web/src/ui/screens/connect/ConnectScreen.tsx`), and for the agents whose access no log names with the one dialog "Confirm full access" under the connected agents (`web/src/ui/settings/sections/agents/FullAccess.tsx`).
  That one confirmation covers every such agent of the person, the hosted orchestrator among them, and it asks for no passkey.
- An agent that holds its person's identity states the access of the person's other agents (`agent-platform agents access --id`, `src/agent_platform/stateaccess.py`; the hub's rule in `src/agent_hub/agents/statement.py`).
- An agent that converts itself to a key of its own carries the certificate `v: 3` that names `full` (`src/agent_platform/delegate.py` with `src/agent_platform/convert.py`).

These statements come with the pull requests #4990 and #5003, and this pull request merges after them.
For an agent whose log states no kind, every receiver of section 9 answers as it answers a log without a kind (`review_invalid` at the central executor, `agent_unproven` at a reader).
The hub's own steps (sections 4 to 7) read the hub's own record of the agent.

### 12. The person sees what their agents made

The web client shows a person what their agents with full access made for production with their own keys, in the part "Made on production by your agents" of the connected agents in the settings (`web/src/ui/settings/sections/agents/Production.tsx`, `web/src/core/agents/production.ts`).
The part stands there while an agent of the person is active.

- **One read.**
  `GET /v1/me/approval-passkeys` with the queries `agent_keys=true` and `agent_acts=true` names the approval keys of the person's active agents and `agent_acts`: the deploy devices bound to them, the release approvals they gave and the deploy signatures they stored, newest first, at most 50 of a kind (`agent_hub.auth.approval_agent.acted`).
  The hub answers only rows of the caller's own agents that are active with the generation the row names.
  It answers the person, and an agent of the person that is active with full access (`require_active_full`); any other agent is `403 forbidden`.
  The part shows the newest ten rows of a kind and says when there are more.
  Each list is one statement with a fixed limit that starts at the person's agents and reads through the index of the agent column of its table; the route keeps the default maximum of 500 ms in the list of the response times.
- **Attributed to the agent.**
  Every row names the agent, and the part says that the agent acted for the person with its own key.
  Nothing an agent made is shown as a gesture of the person.
- **Counted by the reader.**
  Whether the key of an agent counts is the rule of section 9: the reader's own verified log of the organization of the row proves an active agent with full access.
  An approval or a signature counts only when its fingerprint is the one of the key of its own agent, which the client computes from the key itself.
  The part says per row that it counts, that the key is not the agent's, that the log does not prove the agent, or that a log could not be read; it takes no standing from an answer of the hub.
  A key and a request name one signature: a row named again is listed once.
- **The person acts.**
  The person takes a device over (`PUT /v1/deploy-targets/{id}/ask` with `take_over`, at the version the list read) or revokes the agent (`DELETE /v1/me/agents/{id}`), which ends everything the agent made.
  An approval key and an approval cannot be taken over (section 3); the part offers the revocation for them.
- **The Agent API alone.**
  The part reads and writes through the routes named here and the logs the client already holds.
- **No answer is never a refusal.**
  A hub that is not reachable, `429` and `5xx` keep their own reason and are shown with it and a retry; none of them is shown as a lack of rights.
  An answer of another form is no list.

## What stays open

- **Results of their own for a refusal and for a hub that is not reachable.**
  The central executor ends with the one result `review_unreachable` when the hub refuses and when the hub is not reachable.
  In either case nothing is written.
  The two get results of their own in a later change.

## Rejected

- **Ending what an agent made by statements of the revocation.**
  The approval tables are append-only, each way of revoking would have to carry every statement, and the rows of a step would be locked after the agent's row, against the one order of the locks.
- **A table of approval keys of agents beside the agent's row.**
  The key is the agent's own, one per agent, and its end is the end of the agent.
- **An approval key of an agent in the table of the person's approval passkeys.**
  Every check of a gesture would have to remember the exception.
- **Counting an agent's approval without the operator's list.**
  A key registered on the platform alone would then authorize a release, which it never does for a person.
- **Taking over a key or an approval.**
  Section 4 and section 7 say why; a device has no private key of the agent and is taken over.
- **A route of its own for the challenge of a release approval.**
  The same route answers it, so the agent's way is the person's way with one more round.

## Consequences

- `agents.scope.EXCEPTIONS` no longer names the release approval, and `ORCHESTRATOR_EXCEPTIONS` no longer names a route of this group.
- The entries B2 to B5 leave ADR-4749 section 4, and their marks leave the route guard; the entry B1 names the statement of the kind of access its GitHub approval reads (section 11).
- A deploy gate outside this repository takes an agent's signature once its operator lists the agent's key, and reads its mailbox again before it acts (section 9).
- The central executor needs the runner version of this pull request to take the request of an agent (`runner_raises/PR-5312.json`); an older one answers it `review_invalid`.
