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

### O2: a hub under foreign control can withhold a revocation (severity high)

Some receivers verify an approval without trusting the hub: the deploy gate of the other repository, the update service of the runner devices and the central executor for its writes on GitHub.
For a passkey that is enough, since nobody but the person can use it.
An agent's key can be revoked, and only the hub tells about a revocation, so a hub that keeps silent keeps a revoked agent alive for these receivers.

What is needed is a signed and fresh statement of the state:

- Form: `agent-revocation-state`, canonical, with the person, the active agents and their generations, a number that only grows, and `issued_at`.
- Greatest age: 24 hours, which is the longest time an approval stays valid here.
  A shorter one would stop production whenever the signer is away, and a longer one would outlive the approval.
- A receiver without a statement that is valid, fresh and lists the agent refuses with `revocation_state_missing`, `revocation_state_stale` or `agent_revoked`.
  It remembers the highest number it saw, so an older statement does not come back.

**The present trust model has nobody who can sign it.**
The hub's signing key is exactly what the attack assumes to be lost.
The platform root is offline and cannot sign every day.
The person's key is only there when the person or an agent of the person is there, and the agent in question must not vouch for itself.

Two things are missing.

1. A witness that does not run on the host of the hub, with a key the platform root certified for this purpose alone.
2. A way on which the person's revocation reaches that witness without the hub.

Therefore no code is built for O2, and the acts these three receivers verify themselves stay closed to an agent's proof until both exist.
Acts that only the hub decides are not concerned, because the hub checks the agent inside the act (section 2).

### O3: a person confirms an agent they did not start (severity medium)

The kind of access comes from the signed bytes, and nobody but the person can state it.
A person can still confirm a request of unknown origin that asks for full access.
The page that turns issuing on has to show the kind before the confirmation.

### Smaller remainders

- A device that already fetched a sealed request before the revocation can finish it (severity medium).
  Work that asks the hub again before it writes is refused.
- An agent whose person stated another kind than its certificate cannot come back to that log after a removal together with its person (severity low).
  It needs a new pairing.

## Rejected

- **A second sign-in or a software passkey for the agent.**
  It would let an agent look like its person, in the records as well.
- **The check in the request gate alone.**
  The agent may be revoked between the gate and the write.
- **A kind of access that the hub states.**
  A receiver that does not trust the hub could not use it, and a person could be shown another kind than the one signed.
- **Reading an older certificate as full access.**
  An orchestrator made from a session holds such a certificate as well.
