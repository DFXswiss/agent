# ADR-5003: The steps on agents, sign-in and keys are open to the agent with full access

Status: Accepted (implements group A of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4); amends [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 and [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 5 for the steps named here.

- [KONZEPT](../KONZEPT.md): [E-91](../KONZEPT.md#e-91), [E-72](../KONZEPT.md#e-72), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: A person's own agent with full access takes the steps on the person's agents, sign-in and keys through the same routes, with a proof of its own.
  Nobody else gains anything, and the person is told at once.
  Four steps have a form made for the agent, in which what the agent adds or confirms is its own and ends with it.
  No form needs a browser of the person, their presence, a recurring sign-in or a passkey of the account.

(Numbered after its pull request, `adr/README.md`.)

## The rule

The person takes these steps with one signed request of the browser.
Rule [E-107](../KONZEPT.md#e-107) gives their own agent with full access each of them, with the same effect and without a step only the person can take.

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
- **The pairing is the challenge.**
  The hub issued its ID, it expires, and it is confirmed once; the certificate binds the new agent's keys, the person, the generation the hub counts, and the confirming agent.
  A confirmation for another pairing, another person, another kind of access or other keys does not verify.

Rejected: a certificate the person signs in advance for later agents.
It would not end with the revocation of an agent.
Rejected: agents that outlive the one that connected them, with a notice to the person instead.
One revocation ends everything an agent connected, and the person revokes nothing one by one.

An agent connected before certificates named the kind of access proves no full access, so it connects nobody until it is connected again.
Another agent of the person with full access does that (`agents confirm`), or the person where there is none; it happens once and never recurs.
Reading such a certificate as `full` was rejected: one of an orchestrator made from a session has the same form, so that agent, or a hub that lies about the kind, would pass full access on.
An agent that holds a copy of the person's identity key (from before ADR-082, or after a recovery) converts itself first.
It signs its certificate with that identity and names `full` in it, so it connects others at once (section 6).
On an account without a passkey the agent keeps the identity by design and signs the certificate of the new agent with it.
It needs the new form for a session it makes an orchestrator, so that no session gets a copy of the identity (`409 client_outdated` for the old form).
The chain holds eight agents, which bounds the size of an entry.
Ending the hosted orchestrator also ends the agents it connected.

### 5. An agent makes a session the main orchestrator

The person makes a running session of theirs an orchestrator (A3) in two steps: the request, and the handover their identity key signs.
Their agent takes both through the same routes, and the command is `session orchestrator --session`.

- **The handover is signed by who confirmed the session's agent**: the person, or the last agent of its chain.
  The agent has full access in the hosted orchestrator only; made from any other session it stays an agent of a session.
- **The runner decides by itself.**
  It reads the confirming agent from its own verified log and never from the hub.
  It accepts only an active agent with full access of the owner of the task, so a session gets the account of its task's owner and no other.
- **A session still makes nothing an orchestrator**, neither itself nor another one.
- **The device must be able to read a chain** (`log.agent_chain`), else the hub answers `409 peer_outdated`.
- **The session's agent ends with the one that confirmed it** (section 4).
- **It works without a passkey of the account as well.**
  The agent of such an account holds the identity and signs the handover with it.

An agent tool inside the session's virtual machine that is older than this change cannot read a chain.
Its claim fails, the pairing expires, and the request is made again after the update.

### 6. The recovery code lets in an agent

The recovery code of an account with a passkey lets in a new passkey and a new agent (A6, `recover --hub`).
The code opens the identity, and the identity's signature is the proof for both.

- The proof is the identity's signature over the hub's single-use challenge, the person, and the keys of the new agent.
- The passkeys, the other agents and the recovery code stay as they are, and the person is told at once.
- The new agent converts itself to an identity of its own before its first command (ADR-082), and the person can revoke it like every other.
  The certificate of that conversion names full access, signed with the identity the code opened, so this agent connects others at once.
  A hub or a device that does not read that form yet gets the older one, and the agent then connects nobody (section 4).

### 7. What stays with the person

An agent acts with full access until the person revokes it (ADR-4880).
For the steps opened here these rules hold:

- **The person revokes every agent alone.**
  The person connects new ones; an agent never undoes its own revocation.
- **An agent that was connected, and a session that was made an orchestrator, ends with the agent that confirmed it (sections 4 and 5).**
- **The last passkey is never removed.**
  The hub refuses it (`last_passkey`), for the agent as for the person, and the recovery code goes on working.
- **A rotation of the credential key touches neither the identity nor the organizations.**
- **The person is told when an admin is made, and the entry stands in the log.**
- **The person is told of each confirmation of a message, a mail or a session that is given or switched off.**

### 8. Four steps with a form of their own

A passkey, a recovery code, a key bundle and a confirmation are the person's own proofs.
An agent never holds one of the person and never gives one as the person (ADR-4749 section 1 point 7).
Each of these steps therefore has a form in which the agent reaches the same aim with a proof of its own, and what it made ends with it.
In each form the agent's signed request is the proof, the person is told at once, and nobody waits for the person.

- **Adding a passkey (A4): a passkey of the agent itself.**
  A credential an agent registers is the agent's and never the person's.
  - `register/begin {add: true}` and `register/finish` of an agent store the credential with the agent (`hub.agent_passkey`), and nothing that checks a gesture of the person reads that table.
  - A sign-in with it opens a browser session of the agent, with the agent's rights, refusals and audit rows.
  - Every request asks for the agent's row, so the revocation ends the passkey and its sessions at once.
  - It is never a proof for a step, and the hub reads no presence of a person into it.
  - The command is `passkey add-own`; the person sees the passkey with the agent and can remove it alone.

- **A new recovery code (A6): the code of a standby agent.**
  - `recovery new` draws a code and derives from it the ID, the keys and the handover secret of a further agent (`agent_platform.standby`).
    The agent connects that standby agent with its own key (section 4) and claims for it in the same request (`claim` of `POST /v1/me/agents`), because nobody runs it yet.
  - The code works at once, without a browser, a passkey or anybody present.
    `recover --hub` with it makes a computer that agent, and no other agent ends.
  - The person is told and sees the standby agent in the list of agents, with the agent that drew it.
    Revoking it there voids the code alone.
  - It ends with the agent that drew the code, and with it the code and everything the code let in: further agents, a passkey and its browser sessions.
  - The person cannot turn that code into their own one.
    The agent knows it, so it would stay with a thief of the agent's key after the revocation; the person makes a code of their own instead.
  - The person's own code stays valid.
    On an account with a passkey the command also orders a new one from the person: `POST /v1/me/recovery/begin` tells them, their client makes it when they want, and the command waits for nothing of it.
  - An agent never stores the person's own code (`403 forbidden`, `human_only`).
    An agent of its own identity could seal nothing in that slot that opens the identity, so the person would lose their way back.
    With a code that opens the identity, a stolen key would keep the whole account beyond its revocation.
  - The agent of an account without a passkey holds the identity and makes its code as before.

- **Replacing the key bundle of a passkey (A7): staged beside the one in force.**
  The hub sees only a ciphertext, so the client that holds the passkey decides which bundle holds.
  - `PUT /v1/me/bundles/{slot}` of an agent stores the bundle in `hub.bundle_stage`; the one in force stays.
  - The person's next sign-in with the passkey gets both.
    Their browser opens the staged one with the passkey, compares the identity in it with the person's, and writes the one that holds.
  - Writing the one in force again is the way back, and the revocation of the agent ends the staged one.
  - The step of the agent is complete with its request and waits for nobody.
    Only a sign-in with that passkey ever reads the bundle, so nothing is held back until then, and an account without a passkey has no such bundle.

- **The step confirmation (A10): a proof of the agent for its own request.**
  - `POST /v1/agent/step-confirmations/{confirmation_id}/proof` gives a challenge of ADR-4880 over exactly the stored request: its method, address and the hash of its body.
    The agent signs it, and its signature confirms that request once, within five minutes.
  - The row names the agent and its proof and never a passkey of the person.
  - It works for the steps of `agents.scope.AGENT_PROVEN_STEPS` alone, a closed list whose entries each say what is left after a revocation.
    Today this is the removal of an approval key, which gives no approval and which the person undoes by registering the key again.
  - In an account without a passkey nobody could confirm, so the gate asks nothing there.
    It admits a local agent and the hosted orchestrator alike, and an agent that acts as a session stays refused.
  - One entry is open work and no end state.
    Every other step behind the confirmation is a defect of ADR-4749 section 4 and no permission to stay closed; the pull request of its group opens it with a result that ends with the agent:
    - `POST /v1/orgs/{org}/person-acts` (C1): pull request #4990, the group C.
    - `POST /v1/me/approval-passkeys/register/begin` and `register/finish` (B2): not opened yet, group B of ADR-4749 section 4.
    - `POST /v1/workgroups/{wg}/deploy-targets` (B3): not opened yet, group B of ADR-4749 section 4.
    - `POST /v1/deploy-targets/{id}/signatures` (B4): not opened yet, group B of ADR-4749 section 4.
  - No confirmation stands before the release approval `POST /v1/workgroups/{wg}/release-approvals` (B1) and the canary of a release (B5), and both refuse the agent: not opened yet, group B of ADR-4749 section 4.
  - The screens, bridges and secrets that refuse the agent (D1 to D6) are behind no confirmation either: not opened yet, group D of ADR-4749 section 4.
  - Opening the steps of group B here with the agent's proof alone was rejected, because a stolen key could register an approval key or a deploy device, or approve a deploy, and the result would stay after the revocation.

What the agent does not have with these forms, because it would need the secret of the person's authenticator or of their identity:

- A browser the agent signed in with its own passkey holds the keys of no person, so what is encrypted for the person stays closed there.
- The key that seals the bundle of a passkey comes out of that passkey.
  An agent that does not have this key can stage only a bundle the browser refuses, which changes nothing.
- The agent's recovery code opens an agent and not the identity, and the person's new code is shown to the person alone.

Rejected: marking an agent's passkey in the table of the person's passkeys.
Each check of a gesture would have to remember the exception, and one that forgets it turns the agent into the person.
Rejected: an agent's passkey that becomes the person's once they saw the notice, because silence is no approval.
Rejected: a recovery code of an agent that outlives the agent, because a thief of its key would draw one before the revocation.
Rejected: ending the person's own code when an agent asks for a new one, because that locks the person out.
Rejected: replacing the bundle at once and keeping the old one for a way back, because the person would need the way back at the very moment they cannot sign in.
Rejected: a proof of the agent for every step that needs the confirmation, before each of them has a result that ends with the agent.

### 9. The agent that holds the identity states the full access of the account's other agents

The kind of access of an agent stands in the logs as `agent_access {subject, access}`, which only the user's own key writes (ADR-4880).
A person writes it in the web client, agent by agent.
In an account without a passkey nobody signs in to a web client: the agent that registered or recovered the account holds its identity (ADR-082 section 7).
That agent writes the entry for the account's other agents, a local agent with a key of its own and the hosted orchestrator, with the command `agents access --id <agent_id>`.

- **One route.**
  The entry goes through `POST /v1/orgs/{org}/log` like every entry, signed by the identity in the form the log takes.
  The batches of a confirmation or a conversion take no `agent_access` entry.
- **Who.**
  An active agent with full access (section 2) whose row is not one of an identity of its own, in an account without a passkey (`agents.statement.taken`).
  Every other agent is refused `403 forbidden`: an agent of its own identity with full access, a session, a subagent and the agent of another user.
  The log refuses an entry another key signed as well (`log_rights`).
- **Whom.**
  Each agent is named by its ID; no command and no request states all agents at once.
  The subject is an active, confirmed agent of the same user to which the hub's row gives full access: a local agent or the hosted orchestrator.
  An agent made from a session of a task acts as a session and is never stated to be more.
- **What.**
  Only `access: full`.
  Taking full access away stays with the person's own client.
- **Attribution and notice.**
  Each subject is a step of section 3: an audit row `agent.proof` with `proof: agent_key`, the user as actor and the acting agent beside them, and the notification `agent_act` after the commit.
- **Order.**
  The organization's row, the audit lock, the acting agent's row, then each subject's row in the order of the IDs, all held until the commit (ADR-4880 section 2).
  A revocation of the acting agent or of a subject came first and the statement is refused, or waits for the commit.
- **What it does not change.**
  The subject's certificate stays as it is.
  The logs name its full access from then on; an agent whose certificate names no kind still connects further agents only after it was connected again once (section 4).

The person's dialog in the web client is the second way and is unchanged.
On an account with a passkey no agent holds the identity beyond its conversion (section 6), so there the person states it.

Rejected: a route of its own that replaces the certificates, because the hub would then take a second form of the same statement and the logs would not show it.
Rejected: a statement for every agent of the account at once, because the agent would state agents it never named.

## Consequences

- `agents.scope.ORCHESTRATOR_EXCEPTIONS`, the list behind the step confirmation, holds only steps of the groups B and C of ADR-4749 section 4 and the removal of an approval key, which the agent proves itself, and only gets shorter.
- The switch `step_confirmation` decides nothing any more for the steps opened here.
- The web client keeps the words of the opened steps, because stored confirmations still name them.
- The migrations `20270101062213_agent_confirmed_by` and `20270101132200_agent_key_forms` change `hub.agent`, `hub.ceremony` and `hub.step_confirmation`, which a running hub uses.
  The lock step `20270101060003_agent_tables_lock_order` takes these three together with the tables of the other pending migrations before the first of them, in the order of their names, so the migrations run beside a hub of the release before and neither waits for the other (`tests/platform/hub/db/test_release_lock_step.py`).
