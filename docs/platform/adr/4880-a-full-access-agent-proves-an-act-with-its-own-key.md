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
Every statement of the hub that locks or changes an agent's row comes after the audit lock, whether it ends the agent or not.
The one exception is the time of the agent's last use (`agents.keys.touch`): a single update in a transaction of its own, which waits for nothing while it holds the row.
`tests/platform/hub/contexts/test_row_locks.py` lists these statements with their order (`AGENT_WRITES`) and fails for a new one.
A confirmation and a conversion also append to the logs of the person's organizations.
They lock the rows of these organizations before the audit lock, in the order of their IDs (`orgs.logs.lock_orgs`), because every append to a log takes the two in this order.
`tests/platform/hub/agents/test_org_rows_lock_order.py` runs both against a writer that holds such a row.

### 3. The agent's own signature

`agent_hub.agents.proof` has three steps.

1. `issue`: the hub draws a challenge of 32 random bytes for one act, one target and the SHA-256 of its exact content, valid for five minutes.
2. `prove`: the agent signs a canonical statement of the act, the target, the content, the person, the agent, the challenge and the end of its time.
   The hub builds the statement from its own row and never from what the agent sends along.
   A challenge is used once.
3. `act_on`: the act takes the proof once, at the latest 24 hours after the signature, and asks the check of section 2 again.

The statement has no field for an organization.
An act that belongs to an organization names it in its target, `<org>/<name>` (`act_target`, at the hub `Ask.in_org`), so its proof holds in that organization alone.
Every caller of such an act builds the target this way, and so does everyone who verifies it.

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

Since 2027-01-01 (pull request #4990) a person states the kind `full` of an active agent under "Connected agents" (`web/src/core/agents/grant.ts`), with the entry `agent_access` and after a dialog.
The confirmation of a pairing at `/connect` writes the same entry right after the pairing; the pairing itself still issues no certificate of the new form.
An agent that converts itself from its person's identity to a key of its own signs the new form, because the tool that signs it also reads it (`src/agent_platform/convert.py`).

### 7. Receivers that verify an act themselves ask for nothing of the person

Some receivers verify an approval themselves instead of trusting the hub's word: the deploy gate of the other repository, the update service of the runner devices and the central executor for its writes on GitHub.
The rule of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) holds there as well and has no exception.

1. Such a receiver accepts an act of an active agent with full access on the agent's certificate, the agent's signature and the signed log.
   It never asks for an open browser of the person, for their presence, for a sign-in that is not too old or for a passkey of the account.
2. `require_full_agent` and `require_full_act` are that check in all three implementations (`log/wraps`).
   What bounds an act there is the receiver's own, never something the signer or the hub hands it:
   - **The organization.**
     The receiver names the one organization whose log counts for the act, from its own configuration.
     Only the verified log of that organization proves the agent: active, an agent of this active person, with the access `full`.
     The log of another organization never stands in for it.
     Other logs of the person only ever take an agent away, when one of them shows it revoked.
     Everything else is `log_rights`.
   - **The target.**
     The organization is part of what the agent signs (`act_target`, section 3).
     The receiver builds the statement itself, from its own organization, the act and the content it is about to carry out.
   - **The time.**
     The receiver takes a statement only on its own clock and within its own maximum, at most five minutes before the end the statement names.
     The end the signer wrote never widens that.
   - **The use.**
     A challenge counts once.
     The one who drew it remembers it, or the receiver does (`UsedChallenges`), until the statement ends.
3. A full access has no end of its own.
   It ends with the revocation.
   Where the hub decides (sections 2 and 4), that is at once.
   A receiver outside the hub knows a revocation only from the log it verifies, and the hub's own record of a revocation is no entry of that log.
   The entry is written with a key of the person, by one of their clients, after the hub has revoked the agent.
   Until the receiver has verified that entry, it goes on accepting the agent (O2).
   A receiver keeps the highest head it has verified, so a log that goes back or forks is refused (`log_rollback`, `log_fork`).

**What the deploy gate of the other repository has to check** before it accepts an agent's act in place of a passkey; nothing of it is built there yet:

1. The identity key of the person and the organization whose log counts, with a head of its log the operator has checked, are pinned in the gate's own configuration, as the passkeys are, and never taken from the hub's answer.
2. The certificate names exactly this agent, its key and its generation with `access: full`, signed by that identity key.
3. The signed log of that organization, which the gate reads and verifies, shows the agent with full access and no revocation of it.
   The gate keeps the highest head it has verified and refuses an older log or a fork.
   It stores that head permanently.
   If it is lost, the gate accepts no act until the operator has pinned a checked head again.
4. The agent's signature verifies over the statement the gate builds itself from its organization, the act, the target and the content it is about to carry out.
5. The gate takes the statement only on its own clock, within its own maximum before the statement's end, and it remembers the challenge, so a signature counts once.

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
At a receiver that reads the log itself it ends only when that log shows the revocation, which is later than at the hub (section 7 and O2).
At the hub, section 5 makes its use visible to the person; at a receiver outside the hub nothing does.
Section 3 stops a replay and attributes the act to the agent; neither of the two stops a thief who holds the key.
Until the person revokes the agent, nothing here stops the thief.

### O2: a receiver outside the hub learns of a revocation only from the log (severity high, accepted)

This risk is accepted for the rule of ADR-4749.
It concerns only receivers of section 7, and none exists yet.

**At the hub a revocation works at once.**
The check of section 2 refuses a revoked agent inside every act (`401 key_revoked`), and the revocation voids what the agent left open (section 4).
`tests/platform/hub/stepconfirm/test_full_access.py` holds it: `test_a_revoked_agent_and_a_disabled_account_are_refused_as_today`, `test_a_revocation_waits_for_an_act_that_runs_and_stops_the_next`, `test_the_revocation_voids_what_is_open_in_its_own_transaction` and `test_every_way_an_agent_is_revoked_voids_its_proofs`.

**At a receiver outside the hub it works later, and three things remain.**

1. **Until the revocation stands in the log.**
   The hub revokes an agent in its own records.
   The entry in the log follows when a client of the person next runs and writes it.
   Between the two, the key of the revoked agent is enough at such a receiver, and nothing else is needed.
   This time has no fixed length; while no client of the person runs, it does not end.
2. **After that, while the receiver is not given the current log.**
   A receiver gets the log from the hub.
   Whoever controls the hub, or the way the log reaches the receiver, and also holds the key of a revoked agent can keep that agent accepted there.
   The hub alone can neither sign an act nor state a kind of access.
   The same attacker can also give the agent access in an organization where it had none.
3. **A copy of the person's identity key.**
   The receiver's trust rests on the identity key of the person, and an identity never rotates ([ADR-082](082-agent-own-identity.md)).
   An agent paired before ADR-082 held a copy of that key.
   The agent that registered an account without a passkey holds the key itself, and so does one that recovered such an account (ADR-082 section 7).
   Whoever kept such a copy can still sign in the person's name what the log takes from the person alone, a certificate and a kind of access included, and revoking that earlier agent does not change it.
   They can also certify a new agent with full access, which a log that already shows the revocation does not prevent.
   The hub takes a log entry only from a principal it accepts as active, so the copy alone writes nothing there; together with control of the hub, or of the way the log reaches the receiver, it is enough.

**None of the three has an end of its own.**
The first ends when the receiver has verified the entry of the revocation.
The second and the third end only when the operator of the receiver takes the person's identity key out of its configuration.

What limits them:

- A receiver that has verified the revocation once never forgets it, because it refuses a log that goes back or forks.
- A receiver counts only the log of its own organization.
  This does not stop whoever controls the log it is given and holds the key and the `full` certificate of a revoked agent: they can add the agent to that log, also where it never was, as long as no log the receiver has verified shows its removal.
  A receiver without a remembered head also accepts a forged log with the same organization ID.
- Each signature holds for one organization, one act, one target and one content, once, and only within the receiver's own time, so an old one cannot be used again or for something else.

An act a receiver outside the hub accepts may never reach the hub.
The person is then not told, and it is not in the hub's audit.

An end by time would close these only by asking the person again and again.
It would refuse an agent nobody revoked whenever no browser of its person was open, whenever their last sign-in was too long ago, and always on an account without a passkey.
ADR-4749 allows no such refusal.

**Planned follow-up: the hub states the revocation itself.**
The first of the three can be closed without the person.
The hub signs, with its own key, a statement on whether an agent is revoked, for a value the receiver drew just now; the receiver pins the hub's key and takes an act only with a fresh statement that says the agent is not revoked.
That needs no browser, no sign-in and no presence of the person, and it can only ever refuse an agent: the log and the agent's signature stay necessary.
It is not built here, for three reasons.
It needs a route of its own with its contract, its response time and its case in the parity guard, and this base adds no route.
It needs the hub's key pinned at a receiver, and no receiver exists yet.
And a format without the route that serves it could not be tested from end to end.
The pull request that opens the first step a receiver outside the hub verifies builds it, before that step is opened.
It does not close the second and the third, where the hub itself is not to be trusted; those need a way on which a revocation reaches a receiver past the hub and a way to replace an identity, and neither exists today.

### O3: a person confirms an agent they did not start (severity medium)

The kind of access comes from the signed bytes, and nobody but the person can state it.
A person can still confirm a request of unknown origin that asks for full access.
The page that turns issuing on has to show the kind before the confirmation.

### Smaller remainders

- An agent whose person stated another kind than its certificate cannot come back to that log after a removal together with its person (severity low).
  It needs a new pairing.

## Rejected

- **A full access that ends by time unless a browser of the person renews it.**
  It would limit the window of O2, but an agent nobody revoked would lose its access while its person is away, and an account without a passkey could never renew it.
  That restricts the agent against its person, which ADR-4749 rules out.
- **A revocation state signed by the hub or by the platform root as the answer to a hub that is not to be trusted.**
  The hub's key is lost with the hub, and the root is offline and cannot sign every day.
  For a hub that is to be trusted, the hub's own statement is the planned follow-up of O2.
- **A receiver that takes the log of any organization of the person.**
  The kind of access stated in one organization would then count in every other one; section 1 rules that out.
- **A second sign-in or a software passkey for the agent.**
  It would let an agent look like its person, in the records as well.
- **The check in the request gate alone.**
  The agent may be revoked between the gate and the write.
- **A kind of access that the hub states.**
  A receiver that does not trust the hub could not use it, and a person could be shown another kind than the one signed.
- **Reading an older certificate as full access.**
  An orchestrator made from a session holds such a certificate as well.
