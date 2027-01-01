# ADR-5003: The steps on agents, sign-in and keys are open to the agent with full access

Status: Accepted (implements group A of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4); amends [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 and [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 5 for the steps named here.

- [KONZEPT](../KONZEPT.md): [E-91](../KONZEPT.md#e-91), [E-72](../KONZEPT.md#e-72), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: A person's own agent with full access takes the steps on the person's agents, sign-in and keys through the same routes, with a proof of its own.
  Nobody else gains anything, and the person is told at once.
  A few steps stay closed, each because opening it would outlive the revocation of a stolen agent key.

(Numbered after its pull request, `adr/README.md`.)

## The gap

The person takes these steps with one signed request of the browser.
Their own agent was refused, or had to wait until the person confirmed exactly that request with a passkey.
Rule [E-107](../KONZEPT.md#e-107) calls each of them a defect.

## Decision

### 1. A step without a gesture needs no second one

The person takes these steps without a passkey gesture, so there is no gesture to replace.
The agent's proof is the signature of its request.
It binds the method, the address, the whole body and the time, and its nonce is used once (`agent_hub.auth.gate`).
An altered request does not verify, and a repeated one is refused.

- Revoking one agent or all of them (A2).
- Removing a passkey (A5).
- Rotating the credential key (A7).
- Making an admin, by a role, an admission or an invitation (A8).
- Confirming an organization with a `trust` entry (A9).
- Confirming a held message, a held mail or a session that wants to use a key (A11).
- Setting whether such a confirmation is asked for (A12).

### 2. The step asks again in its own transaction

The gate saw the agent when the request came in.
`agent_hub.agents.steps.taken` runs inside the transaction of the step and asks `require_active_full` of ADR-4880 again.
It holds the agent's row until the commit, so a revocation comes either before the step, which is then refused and leaves nothing behind, or after it.
Only the person's active agent with full access passes: a locally connected one, or the hosted orchestrator.

The agent of an ordinary session, a subagent and an orchestrator made from a session keep their limits (rule E-72).
The gate refuses them these routes, and the step would refuse them as well.

A handler calls `taken` by itself.
A hook in the request pipeline was rejected: it would hide the check from the one who reads the step, and it could not know the order of the locks.
`tests/platform/hub/agents/test_steps.py` holds every route of `agents.scope.FULL_ACCESS_STEPS` and both steps of an organization to it.

### 3. Attribution and notice

Each step writes an audit row `agent.proof` with `proof: agent_key`, the person as the actor and the agent beside them.
It is never recorded as a gesture of the person.
The person gets a notification after the commit: the step's own one where there is one (an agent disconnected, a passkey removed, a role changed), else `agent_act`.
It neither delays nor stops the step.

### 4. An agent connects another agent

Connecting an agent (A1) needs the person's passkey, because the person's identity key signs the new agent's certificate.
An agent holds no copy of that key and gets none.
It signs the certificate with its own key instead, in a form of its own (`v: 4`) that names it as the one the access comes from (`via`).

- **Who signed what stays visible.**
  The log entry carries the `chain`: the agents from the one the person confirmed to the one that signed.
  The hub, the runner and the web client each check every signature of it by themselves, so the hub alone can add nobody.
- **Only full access is passed on.**
  The first agent of the chain has a certificate of full access the person signed.
  The certificate names exactly the kind of access the hub gives the new agent: an agent made from a session is never named `full`, and it confirms nobody.
- **Everybody below ends with an agent.**
  Revoking an agent revokes each agent it confirmed, and those they confirmed, in the same transaction at the hub (`hub.agent.confirmed_by`) and at the same entry in the log.
  None of them comes back, and no other organization lets one in again.
  A thief with a stolen key can connect agents, and loses all of them with the one revocation.
- **The pairing is the challenge.**
  The hub issued its ID, it expires, and it is confirmed once; the certificate binds the new agent's keys, the person, the generation the hub counts, and the confirming agent.
  A confirmation for another pairing, another person, another kind of access or other keys does not verify.

Rejected: a certificate the person signs in advance for later agents.
Whoever holds it could connect agents after the revocation.
Rejected: agents that outlive the one that connected them, with a notice to the person instead.
The person would have to find each of them while the thief connects the next.

An agent connected before certificates named the kind of access proves no full access, so it connects nobody until the person connects it again once.
An agent that holds a copy of the person's identity key (from before ADR-082) converts itself first.
The chain holds eight agents, which bounds the size of an entry.
Ending the hosted orchestrator also ends the agents it connected.

### 5. An agent makes a session the main orchestrator

The person makes a running session of theirs an orchestrator (A3) in two steps: the request, and the handover their identity key signs.
Their agent takes both through the same routes, and the command is `session orchestrator --session`.

- **The handover is signed by who confirmed the session's agent**: the person, or the last agent of its chain.
  The agent has full access in the hosted orchestrator only; made from any other session it stays an agent of a session.
- **The runner decides by itself.**
  It reads the confirming agent from its own verified log and never from the hub.
  It accepts only an active agent with full access of the owner of the task, so the hub cannot hand a session an account of its choosing.
- **A session still makes nothing an orchestrator**, neither itself nor another one.
- **The device must be able to read a chain** (`log.agent_chain`), else the hub answers `409 peer_outdated`.
- **The session's agent ends with the one that confirmed it** (section 4).

An agent tool inside the session's virtual machine that is older than this change cannot read a chain.
Its claim fails, the pairing expires, and the request is made again after the update.

### 6. The recovery code lets in an agent

The recovery code of an account with a passkey opened the account to a new passkey, but not to a new agent (A6).
It now does both (`recover --hub`).
Nobody gains anything: who has the code has the identity key and could register a passkey, which is more than an agent.

- The proof is the identity's signature over the hub's single-use challenge, the person, and the keys of the new agent.
- The passkeys, the other agents and the recovery code stay as they are, and the person is told at once.
- The new agent converts itself to an identity of its own before its first command (ADR-082), and the person can revoke it like every other.
  The certificate of that conversion names no kind of access, so this agent connects no other one until the person connects it again once (section 4).

### 7. What protects the person from a stolen agent key

The key acts with full access until the person revokes the agent, which ADR-4880 names as its open point.
For the steps opened here this means:

- **Every agent of the person can be revoked.**
  The person can connect new ones; an agent cannot undo its own revocation.
- **Further agents can be connected and sessions made orchestrators, and all of them end with the stolen one (sections 4 and 5).**
- **Passkeys can be removed, but never the last one.**
  The hub refuses it (`last_passkey`), for the agent as for the person, and the recovery code goes on working.
- **The credential key can be rotated with copies nobody can open.**
  Stored logins and tokens would have to be entered again; the identity and the organizations are not touched.
- **Another admin can be made, who then removes the person from the organization.**
  A locally connected agent could do this before.
  The person is told when the admin is made, and the entry stands in the log.
- **Confirmations of messages, mails and sessions can be switched off or given.**
  The person is told of each.

### 8. What is not opened, and why

Each of these would let someone act after the person revoked the agent, or has no form an agent could use.
They stay defects of ADR-4749 section 4.

- **Adding a passkey (A4).**
  The hub cannot tell an authenticator in software from one the person holds.
  The attack: a thief with the agent's key adds a passkey of their own.
  It signs in as the person, its gestures are recorded as the person's, and it stays when the agent is revoked.
  The closest way is another agent, whose access ends with the one that confirmed it.
- **Replacing the key bundle of a passkey (A7).**
  The key that seals it comes out of the passkey itself, so an agent has nothing valid to send.
  The attack: a replaced bundle locks the person out at the next sign-in with that passkey.
- **A new recovery code, for an agent with an identity of its own (A6).**
  The code opens a copy of the person's identity key, which the agent does not hold and must not get.
  The attack: a thief with the agent's key stores a bundle that opens to nothing.
  The person's code is void from then on, and they notice when they need it.
  `POST /v1/me/recovery/begin` stays closed with it, because it only hands out the challenge for a proof made with that identity key.
- **The step confirmation (A10).**
  It is not a step of its own but the key to every step still behind it.
  The attack: a thief with the agent's key confirms the registration of a deploy target with keys of their own, and then decides what reaches production after the agent is revoked.
  It goes away once the groups B and C of ADR-4749 opened their steps with proofs of their own.

## Consequences

- `agents.scope.ORCHESTRATOR_EXCEPTIONS`, the list behind the step confirmation, holds only steps of ADR-4749 section 4 that are still kept, and only gets shorter.
- The switch `step_confirmation` decides nothing any more for the steps opened here.
- The web client keeps the words of the opened steps, because stored confirmations still name them.
