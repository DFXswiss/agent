# ADR-4880: An agent with full access proves an act with its own key

Status: Accepted (implements the owner's rule of 2026-12-31 that an agent with full access can do what its person can; pull request #4749 records that rule); amends [ADR-082](082-agent-own-identity.md) section 9.1 and [ADR-432](432-any-number-of-orchestrators.md) for the delegation certificate.

- [KONZEPT](../KONZEPT.md): [E-91](../KONZEPT.md#e-91), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The base on which a step that asks a person for a passkey can be opened to an agent with full access.
  The agent signs the exact act with its own key, one check inside the act decides whether it may, and a revocation ends everything the agent left open.
  This decision opens no step.

(Numbered after its pull request, `adr/README.md`.)

## The gap

An agent with full access has the rights of its person, but some steps ask for a passkey gesture, which an agent cannot make.
Such a step is closed to it today.
Opening each step on its own would give every step a check, a proof and a revocation of its own, and one of them would be wrong.

Two things must never happen on the way.
Nobody copies a person's passkey or imitates its gesture, and no record says that a person made a gesture when an agent acted.

## Decision

### 1. The certificate names the kind of access

1. The delegation certificate gets a third form, `v: 3`, whose signed text also carries `access`: `full` or `session`.
   The person's own key signs it, so nobody else can state a kind.
2. An entry that adds an agent states the same `access` beside its certificate, always together with `alongside`.
   The three log verifiers (hub, runner, web) refuse an entry that states another kind than its certificate, or none for a certificate that names one.
3. The new log entry `agent_access {subject, access}` states or changes the kind of an agent that is already in the log.
   Only the person's own key may write it: not the agent, not another agent of the same person and not an admin.
   No background job writes it.
4. A client that confirms a pairing shows the kind it reads out of the bytes it signs (`certTextAccess`), never a text of the hub.
   A hub that shows one kind and has another one signed is therefore visible.
5. **Older certificates stay valid and mean what they mean today.**
   A certificate of the forms 1 and 2 names no kind, and a log then proves none.
   No verifier reads "none" as `full`.
   The hub goes on judging such an agent by its own row.
   An act that something other than the hub verifies needs a proven kind.
6. A kind stated in the log of one organization holds in that log only.

### 2. One check inside the act

`agent_hub.agents.fullaccess.require_active_full` decides for every such act, in the transaction of the act.
It locks the agent's row and passes only an agent that signed the request, is active, was confirmed by its person, acts for that person and has full access.
The hosted orchestrator passes.
An orchestrator made from a session counts as a session and does not.
A certificate that names `session` never passes, whatever the row says.
Everybody else gets the refusals of today: `401 key_revoked` for a revoked agent or a disabled account, `403 forbidden` otherwise.

The order of the locks is fixed: the rows of the act, the audit lock, the agent's row, the rows of the proof.
A revocation takes the same order, so it comes either before the act, which is then refused, or after it.

### 3. The agent's own signature

`agent_hub.agents.proof` has three steps.

1. `issue`: the hub draws a challenge of 32 random bytes for one act, one target and the SHA-256 of its exact content, valid for five minutes.
2. `prove`: the agent signs a canonical statement of the act, the target, the content, the person, the agent, the challenge and the end of its time.
   The hub builds the statement from its own row and never from what the agent sends along.
   A challenge is used once.
3. `act_on`: the act takes the proof once, at the latest 24 hours after the signature, and asks the check of section 2 again.

The audit rows carry `proof: agent_key` and name the agent and the person.
They never look like the gesture of a person.

### 4. A revocation ends what is open

The transaction of the revocation also voids the challenges of the agent and its proven acts that were not acted on yet.
It closes the sealed device requests the agent signed (`failed`, `key_revoked`).
The end of a session and a recovery revoke an agent on other ways; there the requests are no longer served from that moment, and the job `requests.expire` closes their rows.
A step confirmation that a revoked agent gave counts no longer.

### 5. The person is told

`act_on` returns a notification of the kind `agent.account_change` (`agent_act`) for the person, which names the agent, the act and the target.
The caller publishes it after its commit, so it neither delays nor stops the act.
It reaches the open pages over the event stream, like every notification.

### 6. Rollout: readers first

This decision makes the hub, the runner, the web client and the agent tool read the new form and the new entry.
No page issues the new form yet.
An agent tool of an earlier release refuses the new certificate when it claims the pairing, after the person has already confirmed.
The change that opens the first steps for agents turns issuing on, once it can tell which tools read the form.
Section 2 does not depend on it, because the hub judges older certificates by its row.

The hub refuses a batch with a kind of access while an active device of the organization has not announced `log.agent_access` (`409 peer_outdated`), as it does for `alongside`.

A rollback behind this decision is safe only for organizations whose log holds no kind of access, because an older verifier refuses such a log.
Nothing writes one before issuing is turned on.

### 7. The person's client renews the access for receivers that do not trust the hub

Some receivers verify an approval without trusting the hub: the deploy gate of the other repository, the update service of the runner devices and the central executor for its writes on GitHub.
For a passkey the signature is enough, since nobody but the person can use it.
An agent's key can be revoked, and only the hub tells about a revocation, so a hub that keeps silent would keep a revoked agent alive there.

Such a receiver therefore asks for more than the agent's signature: a **renewal** by the identity key of the person and by a browser the person's passkey signed in.

1. It states that this agent, with this generation and this signing key, has full access from `issued_at` to `fresh_until` (`04-crypto.md` section 4.20).
   It is a statement of its own and no log entry, so it adds nothing to a log.
2. It holds for at most 24 hours.
   The attack needs the agent's key and the control of the hub at once, so a day is short against it.
   A shorter time would take the ability away overnight, and a longer one would only widen the window.
3. Two keys sign it: the identity key, and the session key of the browser that renews, with the certificate the person's passkey made for that key at the sign-in.
   An agent can hold a copy of its person's identity (paired before ADR-082, or the agent of an account without a passkey).
   It can hold no session key that a passkey certified, so it signs no renewal, neither for another agent nor for itself after its revocation.
   The session key cannot leave the browser, and its certificate names no secret.
4. An open client of the person renews it without a question as soon as less than 20 hours are left.
   It renews only an agent that its own verified log calls active and of full access, that the hub lists as active, and that the person did not revoke in this browser.
   The kind of access comes from the log alone; an agent whose log names none is never renewed.
   Right before it signs, it reads the signed, hash-chained log up to the head the hub serves now and verifies it.
   A revocation in that chain ends the renewal, and a log that cannot be read, goes back or is refused renews nothing.
5. A client renews for at most 7 days after the end of the session its passkey certified (12 hours at most), and a receiver refuses a later one.
   The person then signs in with the passkey again; the browser stays signed in otherwise.
   The change that lets the first receiver accept an agent's act has to show the person when that sign-in is due.
6. The hub stores the newest renewal and hands it out with the agent (`PUT /v1/me/agents/{id}/renewal`, `GET /v1/me/agents`).
   It can neither make nor extend one.
   It refuses one that does not verify, also one of a passkey the person removed, and clears the stored one when the agent is revoked.
7. `require_fresh` checks a renewal in all three implementations, and `require_full_agent` checks it together with the log.
   A missing renewal and one that is over have their own reason, `access_not_fresh`.
8. When no client of the person was open for 24 hours, the agent cannot make acts that such a receiver verifies until one is opened again.
   The same holds when every open client signed in too long ago, and for an account without a passkey.
   Acts that the hub decides do not need a renewal, because the hub checks the agent inside the act (section 2).

**What the deploy gate of the other repository has to check** before it accepts an agent's act in place of a passkey; nothing of it is built there yet:

1. The identity key of the person is pinned in the gate's own configuration, as the passkeys are, and never taken from the hub's answer.
2. The certificate names exactly this agent, its key and its generation with `access: full`, signed by that identity key.
3. The renewal verifies under the same identity key for the same agent, key and generation.
   By the gate's own clock it is not over, holds at most 24 hours and was not issued more than 120 seconds ahead.
   Its `client` verifies under a passkey pinned in the gate's own configuration, for the pinned origin and RP ID, and the sign-in is not too old (`04-crypto.md` section 4.20).
4. The agent's signature verifies over the statement the gate builds itself from the act, the target and the content it is about to carry out.
   The statement is not over, and its challenge was not used before.
5. It refuses a renewal that is missing or over with a reason of its own, so that a person can tell "open a client or sign in again" from "wrong signature".

The vectors in `contracts/vectors/agent.json` (`fresh`, `require_fresh`) hold for that implementation as well.

### 8. A request a device already fetched ends as well

A device that fetched a sealed request before the revocation asks the hub again right before it does something that lasts on the device itself.
When the agent was revoked in the meantime, the hub answers that the request is closed, and the device ends it without an effect.
A device that gets no answer does not begin.
A request whose effect is a write at the hub needs no such question, because the hub refuses that write.

## What stays open

### O1: the key of the hosted orchestrator can be copied by root of its device (severity high)

The keys of the hosted orchestrator lie on the disk of its VM.
The device also keeps a sealed copy of its state and holds the key that opens it, because the orchestrator moves between VMs (`agent_runner.orchestrator.moves`).
Root of that device can copy the key and act as the agent, for everything its person may do, until the person revokes it.
The hub sees only valid signatures.

Sealing the copy better does not close this, since the device must be able to open it for a move.
The recommendation is a key that never leaves hardware: a signing key made in the TPM or the Secure Enclave of the device and used by the VM through a narrow channel.
A move then makes a new key, which needs a new certificate instead of a copied state.
Root of the device could still have the key sign while it holds the device, but could not take it along.
This needs a new key type in the log or a second signature beside Ed25519, and a way to certify a new key at a move without the person, so it is work of its own.

Until then the acts of the hosted orchestrator are as safe as the platform device it runs on.
A step that production depends on should not rest on this proof alone before the recommendation is built.

**What limits a stolen key.**
Sections 2 and 4 end it: after the revocation the hub refuses every act and voids what was open.
Section 7 ends it at the receivers that do not ask the hub, at the latest 24 hours after the last renewal.
Section 5 makes its use visible to the person, and section 3 stops a replay and attributes the act to the agent; neither of the two stops a thief who holds the key.
Until the person revokes the agent, nothing here stops the thief.

### O2: a compromised hub can hide a revocation from the person's other clients (severity medium)

The renewal of section 7 reduces this risk, which was high: a silent hub gains at most 24 hours, as long as every client that renews knows of the revocation.
One case is left, and it ends by itself.

1. The person is signed in on two clients, A and B, and revokes the agent on A.
2. The attacker controls the hub and holds the agent's key.
   The hub serves B the old log and a list in which the agent is still active.
3. B reads and verifies the log before every renewal, so the hub has to serve it exactly the old head: a log that goes back or forks blocks B.
   An old head alone is no sign of an attack, because the log of a quiet organization can be weeks old.
   So B goes on renewing silently until 7 days after the end of the session its passkey certified.

**The window.**
After the revocation such a receiver accepts the agent's acts for at most 7 days and 36 hours after the last passkey sign-in on B: 12 hours of session, 7 days, and 24 hours of the last renewal.
Before this bound the window had no end.
Signing B out, or removing its passkey from the receiver's configuration, ends it earlier.

Nothing between two clients of a person bypasses the hub today, so B cannot be told.
A question to the person at each renewal would not help either, because B would ask about an agent that B shows as active.
Limits that hold: A keeps its own note of the revocation and never renews that agent again, and the person can still see the agent in the list on B.
Clearing the storage of A removes its note.
After the revocation of a stolen agent a person who distrusts the hub signs out every other client.

A receiver cannot tell the session key of a person's browser that an agent drives through the host bridge from one the person uses.
Such an agent can have the browser renew it; it needs the person's open browser for that, and the revocation in the log ends it there as well.

Closing it fully needs a witness that does not run on the host of the hub, and a way for the revocation to reach it without the hub.
Neither exists, and the change that lets a receiver accept an agent's act has to weigh this remainder for its step.

One older remainder applies here as well.
A hub that serves altered code to a browser can take the identity and use the session key itself (`04-crypto.md` section 9).

### O3: a person confirms an agent they did not start (severity medium)

The kind of access comes from the signed bytes, and nobody but the person can state it.
A person can still confirm a request of unknown origin that asks for full access.
The page that turns issuing on has to show the kind before the confirmation.

### Smaller remainders

- An agent whose person stated another kind than its certificate cannot come back to that log after a removal together with its person (severity low).
  It needs a new pairing.

## Rejected

- **A revocation state signed by the hub or by the platform root.**
  The hub's key is what the attack assumes to be lost, and the root is offline and cannot sign every day.
- **A renewal as a log entry.**
  Every agent would add several entries a day to every log, which every reader verifies forever.
- **A renewal by the identity alone.**
  An agent that holds a copy of its person's identity could renew another agent, or itself after its revocation.
- **A revocation only one client knows, told by the age of the log's head.**
  The client would refuse a head older than a day, and every organization whose log rests for a day would lose the renewal.
  An entry per day that only says the log lives would stay in every log forever, and every reader would verify it.
- **The head of the log inside the renewal.**
  The receiver could compare it only with a log it gets from the same hub.
- **A passkey gesture for every renewal.**
  It would ask the person every day, and a person who confirms without reading protects nothing.
- **A second sign-in or a software passkey for the agent.**
  It would let an agent look like its person, in the records as well.
- **The check in the request gate alone.**
  The agent may be revoked between the gate and the write.
- **A kind of access that the hub states.**
  A receiver that does not trust the hub could not use it, and a person could be shown another kind than the one signed.
- **Reading an older certificate as full access.**
  An orchestrator made from a session holds such a certificate as well.
